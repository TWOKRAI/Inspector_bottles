"""Пробу x8 «баланс» гоняет настоящий ``x8_balance.lua`` на подделке платформы и настоящий клиент.

Робот исполняется в своём потоке строго по очереди с клиентом: ``sleep`` клиента — это шаги робота,
часы клиента — часы подделки. Цены вызовов взяты из замера на VRC (``TimerRead`` 15.7 мс, геттер ~8 мс,
регистр 0.025 мс), в ходе задачи получают десятки тактов в секунду. Поведение контроллера это НЕ
доказывает.

Прогнать клиент вручную по подделке: ``Fake().start()`` и ``drive(fake, tmp_path, monkeypatch)``.
"""

from __future__ import annotations

import importlib
import json
import math
import re
import socket
import sys
import threading
from pathlib import Path

import pytest

pytest.importorskip("lupa")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import extra_read  # noqa: E402
import x8_read  # noqa: E402

SOURCE = (HERE / "x8_balance.lua").read_text(encoding="utf-8")
STATE, STEP, HB, GO, STOP = 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
REASON, STOPPED, RETURN = 0x1608, 0x1609, 0x160A
PERIOD, REQ, MBC, HALT, KIND, SEQ = 0x1620, 0x1621, 0x1622, 0x1623, 0x1624, 0x1625
ANS, PUBSEQ, DONE, CODE = 0x1630, 0x1635, 0x1638, 0x1639
MBC_STATE, MBC_TOKEN = 0x1670, 0x1671
START = (437.0, -266.9, 0.0, 0.0)  # поза приёмки
GARBAGE = 4321  # что лежит в таблице ReadMBC при отказе


class Stop(Exception):
    """Конец прогона подделки."""


class Fake:
    def __init__(
        self,
        *,
        pose=START,
        hand=0,
        mbc: str = "ok",
        server=None,
        travel_gap_ms: float = 30.0,
        sys_offset: float = 0.0,
    ) -> None:
        self.lua = importlib.import_module("lupa.lua52").LuaRuntime(unpack_returned_tuples=True)
        self.regs: dict[int, int] = {}
        self.pos = list(pose)
        self.start_pose = list(pose)
        self.hand = hand
        self.mbc = mbc
        self.server = server
        self.travel_gap_ms = travel_gap_ms
        self.sys_offset = sys_offset
        self.queue: list[list[float]] = []
        self.points: dict = {}
        self.ms = 0.0
        self.t0 = 0.0
        self.override = 100
        self.overrides = 0
        self.tail, self.brake = 2.0, 1.5
        self.braking = False
        self.tasks: list = []
        self.task: str | None = None
        self.ticks = {"f2": 0, "f3": 0}
        self.movls: list[dict] = []
        self.motion_stops: list[int] = []
        self.servo_calls = 0
        self.timer_calls = 0
        self.task_getters: list[bool] = []  # на каждый геттер из задачи: рука шла?
        self.robot_writes: list[int] = []
        self.pose_fail = False
        self.stop_at: tuple[str, int] | None = None
        self.mbc_log: list[tuple[str, bool]] = []  # (вызов, рука шла)
        self.connected = self.poisoned = False
        self.fail_reads = 0
        self.fail_at_movl = 0
        self.freeze_at_movl = 0
        self.frozen = self.dead = self.closing = self.finished = False
        self.error: BaseException | None = None
        self.prints: list[str] = []
        self.link = Link(self)
        self._go, self._back = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._install()

    # ---- очередь: робот и клиент работают по одному ----
    def start(self, source: str | None = None) -> Fake:
        def main() -> None:
            try:
                self.lua.execute(source or SOURCE)
            except BaseException as exc:  # noqa: BLE001 - причину отдаём тесту
                if not self.closing:
                    self.error = exc
            finally:
                self.finished = True
                self._back.set()

        self._thread = threading.Thread(target=main, daemon=True)
        self._thread.start()
        self._wait_robot()
        return self

    def _wait_robot(self) -> None:
        assert self._back.wait(20), "подделка: робот не вернул управление за 20 с"
        self._back.clear()
        if self.error:
            raise AssertionError(f"подделка: программа упала: {self.error}")

    def _yield(self) -> None:
        self._back.set()
        if not self._go.wait(30):
            self.dead = True
            raise Stop("клиент не вернул управление")
        self._go.clear()
        if self.closing:
            self.dead = True
            raise Stop

    def step(self) -> None:
        if self.finished or self.frozen:
            self.ms += 10
            return
        self._go.set()
        self._wait_robot()

    def advance(self, seconds: float) -> None:
        target = self.ms + seconds * 1000
        self.step()
        while self.ms < target:
            self.step()

    def until(self, predicate, limit_s: float = 60.0) -> None:
        deadline = self.ms + limit_s * 1000
        while not predicate():
            assert self.ms < deadline, "подделка: не дождались"
            assert not self.finished, "программа закончилась"
            self.step()

    def clock(self) -> float:
        return self.ms / 1000

    def close(self) -> None:
        self.closing = True
        if self._thread and self._thread.is_alive():
            self._go.set()
            self._thread.join(timeout=10)
            assert not self._thread.is_alive(), "подделка: поток робота не остановился"

    # ---- время и рука ----
    def elapse(self, dt_ms: float) -> None:
        self.ms += dt_ms
        distance = 500 * self.override / 100 * dt_ms / 1000
        while self.queue and distance > 0:
            left = math.dist(self.pos, self.queue[0])
            if left <= distance + 1e-9:
                self.pos = list(self.queue.pop(0))
                distance -= left
                continue
            self.pos = [p + (t - p) * distance / left for p, t in zip(self.pos, self.queue[0])]
            break

    def moving(self) -> bool:
        return bool(self.queue) or bool(self.lua.globals().M8_moving)

    def _tick_tasks(self) -> None:
        if self.dead:
            return
        for name, task in zip(("f2", "f3"), self.tasks):
            self.task = name
            self.ticks[name] += 1
            try:
                task()
            finally:
                self.task = None

    def delay(self, seconds) -> None:
        if self.dead:
            raise Stop
        self.elapse(float(seconds) * 1000)
        for _ in range(3):  # в простое задачи тикают часто
            self._tick_tasks()
        self._yield()

    def movl(self, target, option=None) -> None:
        if self.dead:
            return
        goal = list(self.points[target])
        number = len(self.movls) + 1
        self.movls.append({"target": goal, "override": self.override, "pass": option == "PASS", "task": self.task})
        self.braking = False
        if self.stop_at == ("call", number):
            self.regs[STOP] = 1
        if self.fail_at_movl == number:
            self.fail_reads = 1
        if self.freeze_at_movl == number:
            self.frozen = True  # дальше робот не отвечает
            self._yield()
        self.queue.append(goal)
        turn = 0
        while self.queue:
            if option == "PASS" and len(self.queue) <= 1:
                break
            if option != "PASS" and math.dist(self.pos, self.queue[-1]) <= self.tail:
                break
            self.elapse(self.travel_gap_ms)
            turn += 1
            if turn == 2 and self.stop_at == ("move", number):
                self.regs[STOP] = 1
            self._tick_tasks()
            self._yield()

    def motion_stop(self) -> None:
        if self.dead:
            return
        self.motion_stops.append(len(self.movls))
        if self.queue and not self.braking:
            self.braking = True
            left = math.dist(self.pos, self.queue[0])
            run = min(self.brake, left)
            self.queue = [[p + (t - p) * run / left for p, t in zip(self.pos, self.queue[0])]] if left else []

    # ---- платформа ----
    def read_register(self, addr, _typ):
        self.elapse(0.025)
        value = self.regs.get(int(addr), 0)
        return value - 65536 if value >= 32768 else value

    def write_register(self, addr, _typ, value) -> None:
        if self.dead:
            return
        assert -32768 <= value <= 32767, (addr, value)
        self.elapse(0.025)
        self.robot_writes.append(int(addr))
        self.regs[int(addr)] = int(value) % 65536

    def multi_read(self, addr, count, _typ):
        self.elapse(0.025)
        return self.lua.table_from([self.regs.get(int(addr) + i, 0) for i in range(int(count))])

    def timer_on(self) -> None:
        self.t0 = self.ms

    def timer_read(self):
        self.timer_calls += 1
        self.elapse(15.7)
        return int(self.ms - self.t0)

    def coordinate(self, index: int):
        self.elapse(8.0)
        if self.task:
            self.task_getters.append(self.moving())
        return None if self.pose_fail else self.pos[index]

    def servo_on(self) -> None:
        self.servo_calls += 1

    def declare(self, number, name, x, y, z, r, *_rest) -> None:
        self.points[name] = self.points[int(number)] = [x, y, z, r]

    def write_point(self, point, key, value) -> None:
        self.points[point][("X", "Y", "Z", "RZ").index(key)] = value

    def read_point(self, point, key):
        return self.points[point][("X", "Y", "Z", "RZ").index(key)]

    def set_override(self, value) -> None:
        self.override = value
        self.overrides += 1
        if self.stop_at == ("speed", self.overrides):  # STOP пришёл прямо перед командой хода
            self.regs[STOP] = 1

    def multitask(self, first, *others) -> None:
        self.tasks = list(others)
        first()

    def connect_mbc(self, host, port, _group):
        self.mbc_log.append(("connect", self.moving()))
        assert (host, port) == ("127.0.0.1", 5031)
        self.elapse(20)
        if self.mbc == "absent":
            return -1
        self.connected, self.poisoned = True, False
        return 0

    def read_mbc(self, addr, _typ, count, _group):
        """Как на VRC: pcall всегда True; после таймаута связь отвечает -1, пока её не открыть заново."""
        self.mbc_log.append(("read", self.moving()))
        if self.connected and not self.poisoned and self.fail_reads:
            self.fail_reads -= 1
            self.poisoned = True
            self.elapse(200)
        if not self.connected or self.poisoned:
            return -1, self.lua.table_from([GARBAGE])
        self.elapse(0.1)
        value = self.server.value(int(addr)) if self.server else 0
        return int(count), self.lua.table_from([value])

    def close_mbc(self, _group):
        self.mbc_log.append(("close", self.moving()))
        self.connected = False
        return 0

    def _install(self) -> None:
        g = self.lua.globals()
        g.ReadModbus = self.read_register
        g.WriteModbus = self.write_register
        g.MultiReadModbus = self.multi_read
        g.print = lambda *a: self.prints.append(" ".join(str(x) for x in a))
        g.TimerOn, g.TimerRead = self.timer_on, self.timer_read
        g.DELAY = self.delay
        for index, name in enumerate(("RobotX", "RobotY", "RobotZ", "RobotRZ")):
            g[name] = lambda i=index: self.coordinate(i)
        g.RobotHand = lambda: self.hand
        g.SetGlobalPoint, g.WritePoint, g.ReadPoint = self.declare, self.write_point, self.read_point
        g.MovL = self.movl
        g.PASS = lambda: "PASS"
        g.PassMode = lambda *_a: None
        g.SetOverlapDistance = lambda _v: None
        g.Override = self.set_override
        for name in ("SpdL", "AccL", "DecL", "SpdJ", "AccJ", "DecJ"):
            g[name] = lambda _v: None
        g.MotionStop = self.motion_stop
        g.MultiTask = self.multitask
        g.RobotServoOn = self.servo_on
        g.ConnectMBC, g.ReadMBC, g.CloseMBC = self.connect_mbc, self.read_mbc, self.close_mbc
        g.SetSlaverMBC = g.SetTimeOutMBC = lambda *_a: 0

    # ---- что видно снаружи ----
    def offsets(self) -> list[list[float]]:
        return [[round(t - s, 2) for t, s in zip(m["target"], self.start_pose)] for m in self.movls]


class Link:
    """Modbus порта 504 глазами ПК. Пока клиент здесь, робот стоит."""

    def __init__(self, fake: Fake) -> None:
        self.fake = fake
        self.writes: list[tuple[int, int]] = []

    def _system(self) -> dict[int, int]:
        x, y = self.fake.pos[0] + self.fake.sys_offset, self.fake.pos[1]
        regs: dict[int, int] = {}
        values = ((0x00F0, x), (0x00F2, y), (0x0168, x / 10), (0x016A, -20.0), (0x016E, 5.0))
        for addr, value in values:
            raw = round(value * 1000) & 0xFFFFFFFF
            regs[addr], regs[addr + 1] = raw & 0xFFFF, raw >> 16
        return regs

    def read(self, addr: int, count: int = 1) -> list[int]:
        self.fake.elapse(0.3)
        source = self._system() if addr < 0x1000 else self.fake.regs
        return [source.get(addr + i, 0) for i in range(count)]

    def write(self, addr: int, value: int) -> None:
        self.writes.append((addr, value))
        self.fake.elapse(0.3)
        self.fake.regs[addr] = value & 0xFFFF


@pytest.fixture
def make():
    """Подделки и серверы закрываются после теста."""
    made: list = []

    def build(kind: str = "robot", *, cls: type | None = None, **kwargs):
        if kind == "server":
            item = x8_read.MbcServer(0, **kwargs)
        else:
            item = (cls or Fake)(**kwargs)
        made.append(item)
        return item

    yield build
    for item in reversed(made):
        item.close()


def drive(fake: Fake, tmp_path, monkeypatch, server=None):
    """Настоящий клиент по подделке: вся матрица. Возврат: папка, дошёл ли, вывод, данные отчёта."""
    monkeypatch.setattr(x8_read, "REPORTS", tmp_path)
    if server is not None:
        server.clock = fake.clock
    out: list[str] = []
    folder, done = x8_read.run(
        fake.link, server, ask=lambda _p: "yes", out=out.append, sleep=fake.advance, clock=fake.clock
    )
    data = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    return folder, done, "\n".join(out), data


def go(fake: Fake) -> None:
    fake.link.write(GO, 1)
    fake.until(lambda: fake.regs.get(STATE) == 2)


def command(fake: Fake, kind: int, seq: int) -> None:
    fake.link.write(KIND, kind)
    fake.link.write(SEQ, seq)
    fake.until(lambda: fake.regs.get(DONE) == seq or fake.regs.get(STATE) != 2)


# =====================  БЕЗОПАСНОСТЬ  =========================================
@pytest.mark.parametrize("pose", [START, (437.0, -266.9, -12.34, -62.8)])
def test_targets_change_x_only_and_stay_within_45mm(make, tmp_path, monkeypatch, pose):
    chain = [float(v) for v in re.search(r"local CHAIN = \{([^}]*)\}", SOURCE)[1].split(",")]
    far = float(re.search(r"local FAR_OFF, MAX_OFF = (\d+),", SOURCE)[1])
    assert chain == [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 18, 16, 14, 12, 10, 8, 6, 4, 2, 0]
    assert far == 40
    assert all(0 <= v <= 45 for v in [*chain, far])

    server = make("server")
    fake = make(pose=pose, server=server).start()
    _, done, out, _ = drive(fake, tmp_path, monkeypatch, server)
    assert done, out
    assert len(fake.movls) == 14 * (3 * 20 + 2)  # 14 клеток: 3 цепочки по 20, ход +40 и назад
    for move in fake.movls:
        x, y, z, r = move["target"]
        assert (y, z, r) == (pose[1], pose[2], pose[3])  # ровно как на старте
        assert 0 <= round(x - 437.0, 6) <= 45
        assert move["override"] <= 30
        assert move["task"] is None  # движение командует только f1
    assert sorted({o[0] for o in fake.offsets()}) == [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 40]
    for point in fake.points.values():
        assert point[1:] == [pose[1], pose[2], pose[3]]
        assert 0 <= round(point[0] - 437.0, 6) <= 45


@pytest.mark.parametrize(
    "x, y, reason",
    [(448.0, -266.9, 2), (300.0, 450.0, 2), (-100.0, -266.9, 16), (-0.5, 100.0, 16)],
)
def test_refuses_motion_when_reach_rule_fails(make, x, y, reason):
    fake = make(pose=(x, y, 0.0, 0.0)).start()
    fake.link.write(GO, 1)
    fake.advance(1.0)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, reason)
    assert (fake.movls, fake.servo_calls, fake.points) == ([], 0, {})

    # поза приёмки проходит
    passing = make().start()
    assert passing.regs[STATE] == 1
    # а если к GO рука ушла за край, проверка по фактической позе откажет
    passing.pos = [x, y, 0.0, 0.0]
    passing.link.write(GO, 1)
    passing.advance(1.0)
    assert (passing.regs[STATE], passing.regs[REASON]) == (4, reason)
    assert (passing.movls, passing.servo_calls) == ([], 0)


def test_refuses_motion_without_go_or_with_unreadable_hand(make):
    idle = make().start()
    idle.link.write(KIND, 1)
    idle.link.write(SEQ, 1)
    idle.advance(3.0)
    assert idle.regs[STATE] == 1
    assert (idle.movls, idle.servo_calls) == ([], 0)

    for hand in (None, -1, 2):
        fake = make(hand=hand).start()
        fake.link.write(GO, 1)
        fake.advance(1.0)
        assert (fake.regs[STATE], fake.regs[REASON]) == (4, 15), hand
        assert (fake.movls, fake.servo_calls) == ([], 0), hand

    blind = make()
    blind.pose_fail = True
    blind.start()
    assert (blind.regs[STATE], blind.regs[REASON]) == (4, 1)

    changed = make().start()
    changed.hand = -1  # рука стала нечитаемой между стартом и GO
    changed.link.write(GO, 1)
    changed.advance(1.0)
    assert (changed.regs[STATE], changed.regs[REASON]) == (4, 15)
    assert (changed.movls, changed.servo_calls) == ([], 0)


@pytest.mark.parametrize(
    "stop_at, issued, short_of",
    [
        (("speed", 1), 0, 0.5),  # перед цепочкой
        (("call", 3), 3, 6.5),  # посреди цепочки: третий отрезок уже выдан, его конец +6
        (("speed", 2), 20, 0.5),  # перед ходом +40
        (("move", 21), 21, 30.0),  # во время хода +40
        (("speed", 3), 21, 40.5),  # перед возвратом
        (("move", 22), 22, 40.5),  # во время возврата
    ],
)
def test_stop_is_honoured_in_every_motion(make, stop_at, issued, short_of):
    fake = make()
    fake.stop_at = stop_at
    fake.start()
    go(fake)
    command(fake, 1, 1)
    if fake.regs[STATE] == 2:
        command(fake, 2, 2)
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert len(fake.movls) == issued
    assert (fake.regs[STOPPED], fake.regs[RETURN]) == (1, 2)
    assert fake.queue == []
    assert fake.pos[0] - 437.0 < short_of
    if stop_at[0] != "speed":
        assert fake.motion_stops, "ход не остановлен MotionStop"
        if stop_at[1] == 22:
            assert fake.pos[0] - 437.0 > 1.0  # до старта не доехали
    # после стопа новые команды не исполняются
    fake.link.write(KIND, 1)
    fake.link.write(SEQ, 9)
    fake.advance(2.0)
    assert len(fake.movls) == issued


# =====================  СВЯЗЬ  ================================================
def test_pose_period_zero_publishes_only_on_request(make):
    fake = make().start()
    go(fake)
    fake.task_getters.clear()
    fake.advance(2.0)
    assert fake.regs.get(PUBSEQ, 0) == 0
    command(fake, 1, 1)  # цепочка в режиме «выкл»
    assert fake.regs.get(PUBSEQ, 0) == 0
    assert fake.task_getters == []  # при «выкл» задачи не зовут ни одного геттера
    fake.link.write(REQ, 7)
    fake.until(lambda: fake.regs.get(ANS) == 7)
    assert fake.regs[PUBSEQ] == 1
    fake.advance(1.0)
    assert fake.regs[PUBSEQ] == 1


def test_request_counter_echoed_with_fresh_pose(make):
    fake = make().start()
    go(fake)
    for number, x, expected in ((5, 441.3, 4413), (6, 450.0, 4500)):
        fake.pos = [x, -266.9, -12.0, 45.0]
        fake.robot_writes.clear()
        fake.link.write(REQ, number)
        fake.until(lambda: fake.regs.get(ANS) == number)
        assert [fake.regs[0x1631 + i] for i in range(4)] == [expected, 65536 - 2669, 65536 - 120, 450]
        order = [a for a in fake.robot_writes if a == ANS or 0x1631 <= a <= 0x1634]
        assert order == [0x1631, 0x1632, 0x1633, 0x1634, ANS]  # эхо после позы

    # «идёт ход» (1) кончается с возвратом последнего MovL: задержки не меряются на стоящей руке
    fake.pos = [437.0, -266.9, 0.0, 0.0]
    fake.link.write(KIND, 1)
    fake.link.write(SEQ, 1)
    states = [0]
    while fake.regs.get(DONE) != 1:
        fake.step()
        now = fake.regs.get(0x163A, 0)
        if now != states[-1]:
            states.append(now)
            assert len(fake.movls) == 20 or now == 1
    assert states == [0, 1, 2, 0]


def test_publish_period_limits_the_rate(make):
    fake = make().start()
    go(fake)
    for period, low, high in ((5, 19, 21), (1, 99, 101)):
        fake.link.write(PERIOD, period)
        fake.advance(0.1)
        ticks, published = fake.ticks["f2"], fake.regs[PUBSEQ]
        fake.until(lambda: fake.ticks["f2"] >= ticks + 100)
        done = fake.ticks["f2"] - ticks
        assert low <= (fake.regs[PUBSEQ] - published) * 100 / done <= high, period

    # частоты 5 и 20 Гц задаёт ПК: сколько запросов уходит за 1 с хода при мгновенном ответе
    class Instant:
        def __init__(self) -> None:
            self.now, self.req, self.sent = 0.0, 0, 0
            self.link = self

        def clock(self) -> float:
            return self.now

        def get(self, addr: int) -> int:
            return self.req if addr == ANS else 1

        def write(self, _addr: int, _value: int) -> None:
            self.sent += 1

    for interval, expected in ((0.2, 5), (0.05, 20)):
        session = Instant()
        asker = x8_read.Requester(session, interval)
        for step in range(1000):
            session.now = step / 1000
            asker()
        assert session.sent == expected


def test_missing_mbc_server_skips_mbc_cells_and_keeps_stop(make, tmp_path, monkeypatch):
    server = make("server")
    fake = make(mbc="absent", server=server).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch, server)
    assert done, out
    assert "MBC: клетки пропущены — робот не подключился к 127.0.0.1:5031" in out
    assert [c["mbc"] for c in data["cells"]] == [False] * 7
    assert [call for call, _ in fake.mbc_log] == ["connect"]  # одна попытка, в простое
    assert fake.mbc_log[0][1] is False

    without = make().start()
    _, done, out, data = drive(without, tmp_path, monkeypatch, None)
    assert done, out
    assert "сервер MBC не запущен (--no-mbc)" in out
    assert len(data["cells"]) == 7
    assert without.mbc_log == []

    stopped = make(mbc="absent")
    stopped.stop_at = ("call", 3)
    stopped.start()
    go(stopped)
    stopped.link.write(MBC, 1)
    stopped.advance(0.2)
    assert stopped.movls == []  # неудачный ConnectMBC движения не начинает
    command(stopped, 1, 1)
    stopped.until(lambda: stopped.regs.get(STATE) == 3)
    assert len(stopped.movls) == 3
    assert stopped.regs[STOPPED] == 1
    assert all(not moving for call, moving in stopped.mbc_log if call == "connect")


def test_idle_mbc_connection_is_closed(make):
    server = make("server")
    fake = make(server=server).start()
    go(fake)
    fake.link.write(MBC, 1)
    fake.until(lambda: fake.regs.get(MBC_STATE) == 1)
    assert fake.regs[MBC_TOKEN] == server.token
    fake.advance(1.0)
    assert fake.connected
    off_at = fake.clock()
    fake.link.write(MBC, 0)
    fake.until(lambda: not fake.connected)
    assert fake.clock() - off_at < 4.0
    assert fake.regs[MBC_STATE] == 5
    calls = len(fake.mbc_log)
    fake.advance(5.0)
    assert len(fake.mbc_log) == calls  # ни чтений, ни новых подключений
    assert [c for c, _ in fake.mbc_log].count("close") == 1

    ending = make(server=server).start()
    go(ending)
    ending.link.write(MBC, 1)
    ending.until(lambda: ending.regs.get(MBC_STATE) == 1)
    ending.link.write(KIND, 9)
    ending.link.write(SEQ, 1)
    ending.until(lambda: ending.regs.get(STATE) == 3)
    ending.advance(0.5)
    assert not ending.connected  # программа закончила — соединение закрыто


def test_mbc_failed_read_is_closed_reconnected_and_garbage_ignored(make):
    server = make("server")
    fake = make(server=server)
    fake.fail_reads = 1  # самое первое чтение: в таблице мусор, pcall True
    fake.start()
    go(fake)
    fake.link.write(MBC, 1)
    fake.until(lambda: fake.regs.get(MBC_STATE) == 1)
    assert [c for c, _ in fake.mbc_log][:5] == ["connect", "read", "close", "connect", "read"]
    assert fake.regs[MBC_TOKEN] == server.token != GARBAGE

    fake.fail_at_movl = 3  # таймаут посреди цепочки
    fake.mbc_log.clear()
    command(fake, 1, 1)
    during = [call for call, moving in fake.mbc_log if moving]
    assert during.count("connect") == 0 and during.count("close") == 0
    assert (fake.regs[0x1646], fake.regs[CODE]) == (1, 1)  # один отказ, цепочка дошла
    fake.advance(0.5)
    calls = [call for call, _ in fake.mbc_log]
    assert calls.index("close") < calls.index("connect")
    assert fake.connected and not fake.poisoned

    # MBC включили посреди хода: подключения нет, пока рука не встала
    fake.link.write(MBC, 0)
    fake.until(lambda: not fake.connected)
    fake.mbc_log.clear()
    fake.link.write(KIND, 1)
    fake.link.write(SEQ, 2)
    fake.until(lambda: fake.regs.get(0x163A) == 1)
    fake.link.write(MBC, 1)
    fake.until(lambda: fake.regs.get(DONE) == 2)
    assert [c for c, moving in fake.mbc_log if moving] == []
    fake.until(lambda: fake.connected)


def test_client_refuses_non_local_host(monkeypatch, capsys):
    def forbidden(*_a, **_k):
        raise AssertionError("к сети не обращаться")

    monkeypatch.setattr(x8_read, "ModbusLink", forbidden)
    monkeypatch.setattr(x8_read, "MbcServer", forbidden)
    for host in ("192.168.1.5", "localhost", "0.0.0.0", "127.0.0.2"):
        assert x8_read.main(["run", "--host", host]) == 1
        assert "запрещён" in capsys.readouterr().err
    assert x8_read.main(["stop", "--host", "10.0.0.1"]) == 1
    assert extra_read.HOST == "127.0.0.1"
    assert x8_read.MBC_HOST == "127.0.0.1" and x8_read.MBC_PORT == 5031


# =====================  ЗАМЕРЫ И КЛИЕНТ  ======================================
def test_timer_read_count_does_not_grow_with_loop_repeats(make):
    def counts(source: str, gap: float) -> list[int]:
        server = make("server")
        fake = make(server=server, travel_gap_ms=gap).start(source)
        go(fake)
        got = []
        before = fake.timer_calls
        fake.link.write(PERIOD, 1)
        fake.link.write(MBC, 1)
        fake.advance(1.0)  # простой с отдачей каждый такт и MBC
        got.append(fake.timer_calls - before)
        for number, kind in enumerate((1, 2, 3), 1):
            before = fake.timer_calls
            command(fake, kind, number)
            got.append(fake.timer_calls - before)
        return got

    more = SOURCE.replace("local GET_N, WR_N, TR_N = 30, 2000, 50", "local GET_N, WR_N, TR_N = 90, 6000, 50")
    assert more != SOURCE
    # простой, цепочка, ход со стопом, цены (6 меток серий и 50 вызовов самой серии TimerRead)
    assert counts(SOURCE, 30.0) == [0, 2, 2, 56]
    assert counts(more, 5.0) == [0, 2, 2, 56]


def test_full_run_gives_one_table_one_folder_and_only_reads_system_registers(make, tmp_path, monkeypatch):
    server = make("server")
    fake = make(server=server, sys_offset=0.25).start()
    folder, done, out, data = drive(fake, tmp_path, monkeypatch, server)
    assert done, out
    assert [p.name for p in tmp_path.iterdir()] == [folder.name]
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert report.count("| MBC | отдача позы |") == 1
    assert out.count("| MBC | отдача позы |") == 1
    assert "Ожидаемое время прогона: 3–5 минут" in out
    assert "Ethernet-кабелю" in report
    assert fake.regs[STATE] == 3
    assert fake.offsets()[-1] == [0, 0, 0, 0] and fake.queue == []

    # ПК пишет только свои регистры; в системные — ни одной записи
    written = {addr for addr, _ in fake.link.writes}
    assert written <= {0x1604, 0x1607, 0x1620, 0x1621, 0x1622, 0x1623, 0x1624, 0x1625}
    assert not any(0x00F0 <= a <= 0x00F7 or 0x0168 <= a <= 0x016F for a in written)

    assert [c["setting"] for c in data["cells"]] == ["off", "sysreg", "request", "5hz", "10hz", "20hz", "tick"] * 2
    cells = {(c["mbc"], c["setting"]): c for c in data["cells"]}
    off, system = cells[(False, "off")], cells[(False, "sysreg")]
    assert off["poses_per_s"] == 0 and off["latency_n"] == 0
    assert 10 < off["f2_per_s"] < 60  # в ходе — десятки тактов в секунду
    assert system["poses_per_s"] == 0
    moves = system["sysreg"]["moves"]
    assert [m["kind"] for m in moves] == ["цепочка"] * 3 + ["ход +40 со стопом"]
    assert all(m["distinct_x"] > 3 and "x" in m["changed"] and "y" not in m["changed"] for m in moves)
    assert system["sysreg"]["rest"] == [{"dx_mm": 0.25, "dy_mm": 0.0}] * 2
    assert system["sysreg"]["error"] is None
    for key in ("request", "5hz", "10hz", "20hz", "tick"):
        assert cells[(False, key)]["latency_n"] > 0, key
        assert cells[(False, key)]["poses_per_s"] > 0, key
    assert cells[(False, "5hz")]["poses_per_s"] < 8
    for c in data["cells"]:
        assert 0.5 <= c["halt"]["path_mm"] <= 5, c["halt"]
        assert c["halt"]["echo_ms"] > 0 and c["halt"]["rest_upper_ms"] > 0
        if c["mbc"]:
            assert c["mbc_per_s"] > 0 and c["mbc_bad"] == 0
    costs = data["idle_costs"]
    assert 15.0 <= costs["timer_read_ms"] <= 16.5  # в подделке TimerRead стоит 15.7 мс
    assert 31.0 <= costs["getters_ms"] <= 33.0  # 4 геттера по 8 мс
    assert 0.1 <= costs["writes_ms"] <= 0.2  # 5 записей по 0.025 мс
    assert "0.10 мс на вызов" in out


def test_stalled_program_is_reported_with_servo_warning(make, tmp_path, monkeypatch):
    fake = make()
    fake.freeze_at_movl = 5
    fake.start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch, None)
    assert not done
    assert "программа не отвечает 10 с" in out
    assert "Серво может быть ещё включено" in out
    assert (STOP, 1) in fake.link.writes
    assert data["completed"] is False


def test_taken_port_and_foreign_server_are_not_trusted(make, tmp_path, monkeypatch):
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen(1)
    try:
        with pytest.raises(extra_read.ReaderError, match="занят"):
            x8_read.MbcServer(other.getsockname()[1])
    finally:
        other.close()

    ours, theirs = make("server"), make("server")
    ours.token, theirs.token = 1111, 2222
    fake = make(server=theirs).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch, ours)
    assert done, out
    assert "робот попал не в сервер этого клиента" in out
    assert len(data["cells"]) == 7


def test_real_mbc_server_answers_a_modbus_client(make):
    from pymodbus.client import ModbusTcpClient

    server = make("server")
    client = ModbusTcpClient("127.0.0.1", port=server.port, timeout=2)
    try:
        assert client.connect()
        reply = client.read_holding_registers(0x1000, count=1, device_id=1)
        assert reply.registers == [server.token]
        assert 1000 <= server.token <= 30000
        for _ in range(3):
            client.read_holding_registers(0x1001, count=1, device_id=1)
        assert len(server.series) == 3 and server.call_ms() > 0
    finally:
        client.close()


# =====================  КРУГ 2 (ревью)  =======================================
class SlowSetup(Fake):
    """PassMode занимает время и отдаёт управление: ПК успевает увидеть STATE и прислать команду."""

    def _install(self) -> None:
        super()._install()

        def pass_mode(*_args) -> None:
            self.elapse(30)
            self._tick_tasks()
            self._yield()

        self.lua.globals().PassMode = pass_mode


class IdleMovL(Fake):
    """MovL без ошибки и без движения (выключенное серво). deaf: какие цели не едут."""

    deaf: tuple[str, ...] = ()

    def movl(self, target, option=None) -> None:
        if not self.deaf or target in self.deaf:
            self.movls.append({"target": list(self.points[target]), "override": self.override, "task": self.task})
            self.elapse(1.0)
            return
        super().movl(target, option)


class LostReturn(IdleMovL):
    deaf = ("GL_PROBE",)  # не едет только возврат в старт


class NoStop(Fake):
    def motion_stop(self) -> None:
        self.motion_stops.append(len(self.movls))


class F2Blind(Fake):
    def coordinate(self, index: int):
        value = super().coordinate(index)
        return None if self.task == "f2" else value


class ZeroBased(Fake):
    def multi_read(self, addr, count, _typ):
        self.elapse(0.025)
        return self.lua.table_from({i: self.regs.get(int(addr) + i, 0) for i in range(int(count))})


class BadStopRegister(Fake):
    broken = False

    def read_register(self, addr, typ):
        if self.broken and int(addr) == STOP:
            return None
        return super().read_register(addr, typ)


class F2Dies(Fake):
    die = failed = False
    stops_in_failed_tick: int | None = None

    def multitask(self, first, *others) -> None:
        f2, f3 = others

        def watched() -> None:
            before, was = len(self.motion_stops), self.failed
            f2()
            if self.failed and not was:
                self.stops_in_failed_tick = len(self.motion_stops) - before

        super().multitask(first, watched, f3)

    def multi_read(self, addr, count, typ):
        if self.die and self.queue:
            self.failed = True
            raise RuntimeError("boom")
        return super().multi_read(addr, count, typ)


class DeafPoint(Fake):
    def write_point(self, point, key, value) -> None:
        return None


class F1Breaks(Fake):
    armed = False

    def delay(self, seconds) -> None:
        if self.armed and self.queue and not self.task:
            self.armed = False
            raise RuntimeError("f1 boom")
        super().delay(seconds)


def test_first_command_survives_slow_setup(make):
    fake = make(cls=SlowSetup).start()
    go(fake)
    command(fake, 3, 1)  # команда ушла, пока f1 ещё в PassMode
    assert fake.regs[DONE] == 1


def test_return_is_confirmed_by_arrival_not_by_calm(make, tmp_path, monkeypatch):
    fake = make(cls=LostReturn).start()
    go(fake)
    command(fake, 2, 1)  # ход +40 дошёл, возврат не поехал
    assert fake.regs[CODE] == 5
    fake.until(lambda: fake.regs.get(STATE) in (3, 4, 5))
    assert fake.regs[RETURN] not in (1, 5)

    other = make(cls=LostReturn).start()
    with monkeypatch.context() as patch:
        patch.setattr(x8_read, "HALT_DELAY_S", 5.0)  # стоп замера после прихода: рука на +40
        _, done, out, data = drive(other, tmp_path, monkeypatch)
    assert not done and data["completed"] is False
    assert "рука НЕ в старте: 40.0 мм" in out

    # то же после STOP посреди хода +40
    stopped = make()
    stopped.stop_at = ("move", 61)
    stopped.start()
    _, done, out, _ = drive(stopped, tmp_path, monkeypatch)
    assert not done and "рука НЕ в старте: " in out

    # и после Ctrl+C посреди хода +40
    broken = make().start()
    raised: list[int] = []

    def sleep(seconds: float) -> None:
        broken.advance(seconds)
        if len(broken.movls) == 61 and not raised:
            raised.append(1)
            raise KeyboardInterrupt

    monkeypatch.setattr(x8_read, "REPORTS", tmp_path)
    out = []
    _, done = x8_read.run(broken.link, None, ask=lambda _p: "yes", out=out.append, sleep=sleep, clock=broken.clock)
    text = "\n".join(out)
    assert not done and "прервано Ctrl+C" in text and "рука НЕ в старте: " in text


def test_default_clock_resolves_below_a_millisecond():
    clock = x8_read.run.__kwdefaults__["clock"]
    steps, last = [], clock()
    while len(steps) < 20:
        now = clock()
        if now != last:
            steps.append(now - last)
            last = now
    assert min(steps) < 0.001


def test_stop_to_rest_is_an_upper_bound_with_loop_step(make, tmp_path, monkeypatch):
    fake = make()
    fake.brake = 0.0  # рука встаёт мгновенно
    fake.start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert done, out
    halt = data["cells"][0]["halt"]
    assert halt["path_mm"] == 0.0
    assert 40 <= halt["step_ms"] <= 90  # проход ожидания: 25 мс паузы и 4 геттера по 8 мс
    assert 0 < halt["rest_upper_ms"] < 300
    assert f"≤ {halt['rest_upper_ms']} (шаг {halt['step_ms']})" in out
    assert x8_read.rest_text(-12, 60) == "не измерено (расчёт дал -12 мс)"


def test_broken_mbc_marks_cell_and_next_cell_reconnects(make, tmp_path, monkeypatch):
    class MbcDies(Fake):
        def movl(self, target, option=None) -> None:
            if len(self.movls) + 1 == 437:  # первая клетка с MBC
                self.fail_reads = 3
            super().movl(target, option)

    server = make("server")
    fake = make(cls=MbcDies, server=server).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch, server)
    assert done, out
    with_mbc = [c for c in data["cells"] if c["mbc"]]
    assert [c["mbc_worked"] for c in with_mbc] == [False] + [True] * 6
    assert with_mbc[0]["mbc_state"] == 3
    assert out.count("вкл, MBC не работал") == 1


def test_stop_that_does_not_stop_aborts_the_run(make, tmp_path, monkeypatch):
    fake = make(cls=NoStop).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and "MotionStop не остановил" in out
    assert len(fake.movls) == 61 and data["cells"] == []  # ни возврата, ни следующих клеток


def test_far_move_without_displacement_aborts_the_run(make, tmp_path, monkeypatch):
    fake = make(cls=IdleMovL).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and "ход +40 мм не сдвинул руку" in out
    assert len(fake.movls) == 61 and data["cells"] == []


def test_requests_are_counted_sent_in_motion_late_and_unanswered(make, tmp_path, monkeypatch):
    fake = make(cls=F2Blind).start()  # f2 не может прочитать позу: ответов нет
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert len(data["cells"]) == 7, out
    assert not done and "Позу руки прочитать не удалось" in out  # позу не подтвердили: не «готово»
    cell = next(c for c in data["cells"] if c["setting"] == "request")
    assert cell["latency_n"] == 0 and cell["requests_late"] == 0
    assert cell["requests_sent"] >= 3 and cell["requests_lost"] == cell["requests_sent"]
    assert f"без ответа {cell['requests_lost']}" in out

    normal = make().start()
    _, done, out, data = drive(normal, tmp_path, monkeypatch)
    assert done, out
    for c in data["cells"]:
        if c["setting"] not in ("off", "sysreg"):
            assert c["requests_sent"] == c["latency_n"] + c["requests_late"] + c["requests_lost"], c["setting"]
            assert c["requests_lost"] == 0


def test_sysreg_change_rate_is_a_lower_bound_next_to_read_rate(make, tmp_path, monkeypatch):
    fake = make().start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert done, out
    move = next(c for c in data["cells"] if c["setting"] == "sysreg")["sysreg"]["moves"][0]
    assert move["reads_per_s"] >= move["changes_per_s"] > 0
    assert f"смен X в секунду не меньше {move['changes_per_s']} (читали {move['reads_per_s']} раз/с)" in out


def test_sysreg_that_never_reads_makes_no_comparison(make, tmp_path, monkeypatch):
    fake = make().start()
    original = fake.link.read

    def read(addr: int, count: int = 1):
        if addr < 0x1000:
            raise extra_read.ReaderError("чтение 0x00F0: illegal address")
        return original(addr, count)

    fake.link.read = read
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert done, out
    assert "цепочка с чтением и без: не измерено" in out
    assert "цепочка с этим чтением" not in out


def test_f2_failure_before_go_has_its_own_reason_and_text(make):
    fake = make(cls=ZeroBased).start()
    fake.advance(0.5)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, 12)
    assert x8_read.Block(x8_read.read_all(fake.link)).text()
    assert (fake.movls, fake.servo_calls) == ([], 0)


def test_stop_is_written_even_when_the_client_fails(make, tmp_path, monkeypatch):
    fake = make().start()
    original = fake.link.write

    def write(addr: int, value: int) -> None:
        original(addr, value)
        if addr == GO:  # запись дошла, ответ потерян
            raise extra_read.ReaderError("запись 0x1604: timeout")

    fake.link.write = write
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert not done and (STOP, 1) in fake.link.writes
    assert "Серво может быть ещё включено" in out

    other = make().start()

    def boom(*_args):
        raise ValueError("непредвиденное")

    monkeypatch.setattr(x8_read, "cell", boom)
    printed: list[str] = []
    monkeypatch.setattr(x8_read, "REPORTS", tmp_path)
    with pytest.raises(ValueError):
        x8_read.run(other.link, None, ask=lambda _p: "yes", out=printed.append, sleep=other.advance, clock=other.clock)
    assert (STOP, 1) in other.link.writes
    assert "Серво может быть ещё включено" in "\n".join(printed)


def test_override_is_left_low_while_servo_is_on(make, tmp_path, monkeypatch):
    fake = make().start()
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert done, out
    assert fake.override == 10
    stopped = make()
    stopped.stop_at = ("call", 3)
    stopped.start()
    go(stopped)
    command(stopped, 1, 1)
    stopped.until(lambda: stopped.regs.get(STATE) == 3)
    stopped.advance(0.2)
    assert stopped.override == 10


# ----- охранники без тестов (п. 15) -----
@pytest.mark.parametrize("axis, shift", [(1, 5.0), (0, 50.0)])  # ушла вбок; уехала дальше +45
def test_return_is_not_commanded_off_the_x_segment(make, axis, shift):
    fake = make().start()
    go(fake)
    fake.link.write(KIND, 2)
    fake.link.write(SEQ, 1)
    fake.until(lambda: fake.regs.get(0x163A) == 2)
    fake.until(lambda: fake.queue == [])
    fake.pos[axis] = fake.start_pose[axis] + shift
    fake.until(lambda: fake.regs.get(DONE) == 1)
    assert fake.regs[CODE] == 5
    assert len(fake.movls) == 1  # только ход +40


def test_command_is_refused_when_arm_left_the_start(make):
    fake = make().start()
    go(fake)
    fake.pos[1] += 5.0
    command(fake, 1, 1)
    assert (fake.regs[CODE], fake.movls) == (5, [])


def test_go_is_refused_when_pose_moved_since_program_start(make):
    fake = make().start()
    fake.pos[0] -= 5.0
    fake.link.write(GO, 1)
    fake.advance(1.0)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, 6)
    assert (fake.movls, fake.servo_calls) == ([], 0)


def test_unreadable_stop_register_counts_as_stop(make):
    fake = make(cls=BadStopRegister).start()
    go(fake)
    fake.link.write(KIND, 2)
    fake.link.write(SEQ, 1)
    fake.until(lambda: fake.regs.get(0x163A) == 1)
    fake.broken = True
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert fake.regs[STOPPED] == 1 and fake.motion_stops
    assert len(fake.movls) == 1 and fake.pos[0] - 437.0 < 39.0


def test_f2_failure_during_motion_stops_the_arm(make):
    fake = make(cls=F2Dies).start()
    go(fake)
    fake.die = True
    command(fake, 2, 1)
    fake.until(lambda: fake.regs.get(STATE) in (3, 4, 5))
    assert fake.regs[STOPPED] == 3 and fake.motion_stops
    assert len(fake.movls) == 1 and fake.pos[0] - 437.0 < 30.0
    assert fake.stops_in_failed_tick == 1  # стоп в том же такте, где f2 упала, а не на следующем


def test_point_that_was_not_written_refuses_before_motion(make):
    fake = make(cls=DeafPoint).start()
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, 3)
    assert (fake.movls, fake.servo_calls) == ([], 0)


def test_f1_failure_during_motion_calls_motion_stop(make):
    fake = make(cls=F1Breaks).start()
    go(fake)
    fake.link.write(KIND, 2)
    fake.link.write(SEQ, 1)
    fake.until(lambda: fake.regs.get(0x163A) == 1)
    fake.armed = True  # следующая пауза f1 при движущейся руке бросит ошибку
    fake.until(lambda: fake.regs.get(STATE) == 5)
    assert fake.motion_stops == [1]


def test_second_ctrl_c_and_one_failed_stop_write_still_end_with_stop_and_report(make, tmp_path, monkeypatch):
    fake = make().start()
    original = fake.link.write
    failed: list[int] = []

    def write(addr: int, value: int) -> None:
        if addr == STOP and not failed:  # первая запись STOP не прошла
            failed.append(1)
            raise extra_read.ReaderError("запись 0x1607: чужой ответ")
        original(addr, value)

    fake.link.write = write

    def sleep(seconds: float) -> None:
        if len(fake.movls) == 61:  # Ctrl+C жмут снова и снова
            raise KeyboardInterrupt
        fake.advance(seconds)

    monkeypatch.setattr(x8_read, "REPORTS", tmp_path)
    out: list[str] = []
    folder, done = x8_read.run(fake.link, None, ask=lambda _p: "yes", out=out.append, sleep=sleep, clock=fake.clock)
    assert not done and (STOP, 1) in fake.link.writes
    assert "STOP записан." in "\n".join(out)
    assert (folder / "report.md").exists()
    assert "проверьте, где рука" in (folder / "report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("what", ["return_code", "pose"])
def test_finished_matrix_is_not_done_without_return_code_and_start_pose(make, tmp_path, monkeypatch, what):
    fake = make().start()
    original = fake.link.read

    def read(addr: int, count: int = 1):
        if addr == RETURN and count == 1:  # конец прогона: подменяем то, что клиент проверяет
            if what == "return_code":
                fake.regs[RETURN] = 4
            else:
                fake.pos[0] = fake.start_pose[0] + 5.0
        return original(addr, count)

    fake.link.read = read
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert len(data["cells"]) == 7, out
    assert not done and data["completed"] is False
    assert ("вернуться не вышло" if what == "return_code" else "рука НЕ в старте: 5.0 мм") in out


def test_rounding_of_three_axes_is_not_reported_as_off_start():
    assert x8_read._where(0.174) == "Рука в старте."  # по 0.1 мм на X, Y, Z после округления регистров
    assert "рука НЕ в старте: 0.3 мм" in x8_read._where(0.3)
