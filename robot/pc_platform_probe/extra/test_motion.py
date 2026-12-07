"""Тесты проб с движением: настоящие ``x4..x7.lua`` в Lua 5.2 (lupa) на подделке контроллера.

Доказывает: без GO ничего не двигается, отказы и оболочка работают, STOP не даёт новых команд
хода, программы и ``motion_read.py`` согласованы по раскладке. НЕ доказывает: поведение VRC и
контроллера Delta — подделка знает только то, что в неё записано. Соединений нет.

Факты, снятые на VRC 2026-12-07 и перенесённые в подделку: ``ReadModbus "W"`` отдаёт знаковое;
``WriteModbus "W"`` вне -32768..32767 бросает ошибку; ошибка без ``pcall`` в задаче останавливает
весь проект (``pcall`` вокруг MovL в f1 её не ловит).

Ожидаемые значения — литералы.

Запуск:
    uv run --no-project --with lupa --with pymodbus==3.15.0 --with pytest \\
        python -m pytest robot/pc_platform_probe/extra/test_motion.py -q
"""

from __future__ import annotations

import importlib
import json
import math
import sys
from pathlib import Path

import pytest

pytest.importorskip("lupa")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import extra_read  # noqa: E402
import motion_read  # noqa: E402

X4, X5, X6, X7 = "x4_tasks.lua", "x5_auxtasks.lua", "x6_offsets.lua", "x7_unreachable.lua"
PROGRAMS = (X4, X5, X6, X7)
NUMBER = {X4: 4, X5: 5, X6: 6, X7: 7}

STATE, STEP, HB, GO, STOP = 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
REASON, STOPPED, RETURN = 0x1608, 0x1609, 0x160A
START = (413.9, -277.6, -70.0, 45.0)  # поза владельца на VRC

LUA_HELPERS = """
local mt = {}
mt.__add = function(a, b)
  local t = a
  if type(a) == "string" then t = setmetatable({point = a, X = 0, Y = 0, Z = 0, RZ = 0}, mt) end
  t[b.key] = t[b.key] + b.value
  return t
end
local function offset(key) return function(v) return setmetatable({key = key, value = v}, mt) end end
X, Y, Z, RZ = offset("X"), offset("Y"), offset("Z"), offset("RZ")
__cut, __restart = false, false
local function in_coroutine()
  local co, main = coroutine.running()
  return co ~= nil and main ~= true
end
function __wrap_timer(py)
  return function()
    if __cut and in_coroutine() then __cut = false; coroutine.yield() end
    return py()
  end
end
function __wrap_delay(py)
  return function(s)
    if __restart and in_coroutine() then __restart = false; coroutine.yield() end
    return py(s)
  end
end
function __run(f)
  local co = coroutine.create(f)
  local ok, err = coroutine.resume(co)
  if not ok then error(err, 0) end
end
"""


class Stop(Exception):
    """Подделка «оператор нажал Stop» — конец прогона."""


class Fake:
    """Регистры, рука с очередью ходов и планировщик задач.

    Блокирующий MovL: ``ticks_per_move`` тиков задач в пути, возврат за ``tail`` мм до цели;
    остаток рука доезжает за DELAY. MovL с PASS только ставит цель в очередь.
    """

    def __init__(
        self,
        *,
        pose=START,
        ticks_per_move: int = 4,
        idle_ticks: bool = True,
        move_ticks: bool = True,
        tail: float = 2.0,
        unreach: str = "moves",
        cut: bool = False,
        aux_restart: bool = False,
        jitter_after: int = 0,
        offset_scale: float = 1.0,
        tick_on_override: bool = False,
        deaf_unreach: bool = False,
    ) -> None:
        self.lua = importlib.import_module("lupa.lua52").LuaRuntime(unpack_returned_tuples=True)
        self.regs: dict[int, int] = {}
        self.pos = list(pose)
        self.queue: list[list[float]] = []
        self.points: dict = {}
        self.ms = 0.0
        self.t0 = 0.0
        self.delays = 0
        self.limit = 20000
        self.end_ticks = 0
        self.dead = False
        self.override = 100
        self.tasks: list = []
        self.aux: list = []
        self.in_task = False
        self.ticks_per_move = ticks_per_move
        self.idle_ticks = idle_ticks
        self.move_ticks = move_ticks
        self.tail = tail
        self.unreach = unreach
        self.cut = cut
        self.aux_restart = aux_restart
        self.jitter_after = jitter_after
        self.jitter = False
        self.offset_scale = offset_scale
        self.tick_on_override = tick_on_override
        self.deaf_unreach = deaf_unreach  # f2 перестаёт тикать с недостижимого MovL
        self.project_error: str | None = None
        self.range_errors: list[tuple[int, int]] = []
        self.far_write_ignored = False
        self.pose_fail = False
        self.point_fail = False
        self.write_ignored = False
        self.stop_at: tuple[str, int] | None = None
        self.stop_pending = False
        self.operator = None  # «ПК»/человек, действующий между тиками f1
        self.movls: list[dict] = []
        self.motion_stops: list[int] = []  # сколько MovL было выдано к моменту MotionStop
        self.stops_during: list[int] = []  # то же, но MotionStop пришёл, пока MovL не вернулся
        self.travelling = False
        self.overrides = 0
        self.declared = 0
        self.chain_open = False
        self.chain_writes: list[int] = []
        self.multi_reads: list[int] = []
        self.servo_fail = False  # RobotServoOn бросает ошибку
        self.servo_calls: list[tuple[int, int]] = []  # на каждый вызов: (GO, сколько MovL уже выдано)
        self.servo_offs = 0
        self.twist = 0.0  # платформа вдобавок крутит RZ на ходах со смещением
        self.alarm_at = 0  # номер MovL, на котором авария: вызов не возвращается
        self.task_timer_steps: list[int] = []
        self.task_delay_steps: list[int] = []
        self.farthest = 0.0
        self.prints: list[str] = []
        self._install()

    # ---- регистры и время ----
    def read(self, addr, _typ):
        value = self.regs.get(int(addr), 0)
        return value - 65536 if value >= 32768 else value

    def write(self, addr, _typ, value):
        if self.dead:
            return
        if not -32768 <= value <= 32767:
            self.range_errors.append((int(addr), int(value)))
            raise ValueError("The value range is -32768~32767")
        if self.chain_open:
            self.chain_writes.append(int(addr))
        self.regs[int(addr)] = int(value) % 65536

    def multi_read(self, addr, count, _typ):
        self.multi_reads.append(int(count))
        return self.lua.table_from([self.regs.get(int(addr) + i, 0) for i in range(int(count))])

    def timer_on(self):
        self.t0 = self.ms

    def timer_read(self):
        self.ms += 0.5
        if self.in_task:
            self.task_timer_steps.append(self.regs.get(STEP, 0))
        return round(self.ms - self.t0)

    # ---- рука ----
    def _speed(self) -> float:
        return 500 * self.override / 100

    def _advance(self, distance: float) -> None:
        while self.queue and distance >= 0:
            target = self.queue[0]
            left = math.dist(self.pos, target)
            if left <= distance + 1e-9:
                self.pos = list(self.queue.pop(0))
                distance -= left
                continue
            self.pos = [p + (t - p) * distance / left for p, t in zip(self.pos, target)]
            break
        self.farthest = max(self.farthest, math.dist(self.pos[:3], self.start[:3]))

    def _coordinate(self, index: int):
        if self.pose_fail:
            return None
        value = self.pos[index]
        if index == 0 and self.jitter:
            value += 0.2 if self.delays % 2 else -0.2  # меняется от чтения f1 к чтению f1
        return value

    def motion_stop(self):
        if self.dead:
            return
        self.motion_stops.append(len(self.movls))
        if self.travelling:
            self.stops_during.append(len(self.movls))
        self.queue = []

    def _tick_tasks(self, cut: bool = False) -> None:
        if self.dead:
            return
        self.in_task = True
        self.lua.globals()["__cut"] = cut
        try:
            for task in self.tasks:
                self.run_task(task)
        except Exception as exc:  # ошибка без pcall в задаче: стоит весь проект
            self.project_error = str(exc)
            self.dead = True
            self.queue = []
            raise Stop from exc
        finally:
            self.lua.globals()["__cut"] = False
            self.in_task = False

    def _target(self, target) -> list[float]:
        if isinstance(target, (str, int, float)):
            return list(self.points[target])
        base = self.points[target["point"]]
        goal = [base[i] + target[key] * self.offset_scale for i, key in enumerate(("X", "Y", "Z", "RZ"))]
        goal[3] += self.twist
        return goal

    def movl(self, target, option=None):
        if self.dead:
            return
        goal = self._target(target)
        number = len(self.movls) + 1
        is_pass = option == "PASS"
        self.movls.append(
            {
                "target": goal,
                "pass": is_pass,
                "override": self.override,
                "step": self.regs.get(STEP, 0),
                "in_task": self.in_task,
            }
        )
        self.jitter = number == self.jitter_after
        if number == self.alarm_at:
            self.dead = True
            raise Stop
        if self.aux_restart and number == 1:
            self.lua.globals()["__restart"] = True
        if self.stop_at == ("call", number):
            self.regs[STOP] = 1
        if math.hypot(goal[0], goal[1]) > 600:
            self._unreachable(goal, number)
            return
        self.queue.append(goal)
        if is_pass:
            self.chain_open = True
            return
        path = [self.pos, *self.queue]
        length = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
        self._travel(max(length - self.tail, 0.0), number)
        self.chain_open = False

    def _travel(self, distance: float, number: int) -> None:
        step = distance / self.ticks_per_move
        self.travelling = True
        for i in range(self.ticks_per_move):
            if not self.queue:
                break
            self._advance(step)
            self.ms += step / self._speed() * 1000
            if i == 1 and self.stop_at == ("move", number):
                self.regs[STOP] = 1
            if self.move_ticks:
                self._tick_tasks(cut=self.cut and i == self.ticks_per_move - 1)
        self.travelling = False
        if self.stop_at == ("tail", number):
            self.stop_pending = True

    def _unreachable(self, goal: list[float], number: int) -> None:
        if self.deaf_unreach:
            self.move_ticks = False
            self.idle_ticks = False
        if self.unreach == "raise":
            raise ValueError("target out of range")
        if self.unreach == "returns":
            return
        if self.unreach == "hang":
            for _ in range(3):
                self._tick_tasks()
            self.dead = True
            raise Stop
        self.queue = [goal]
        if self.unreach == "tail_far":  # проехал 10 мм, вернулся, доезжает до 100 мм от старта
            left = math.dist(self.pos, goal)
            self.queue = [[p + (g - p) * 100 / left for p, g in zip(self.pos, goal)]]
            self._travel(10.0, number)
            return
        if self.unreach == "early":  # проехал 10 мм, вернулся, ещё 3 мм доезжает
            left = math.dist(self.pos, goal)
            self.queue = [[p + (g - p) * 13 / left for p, g in zip(self.pos, goal)]]
            self._travel(10.0, number)
            return
        self._travel(math.dist(self.pos, goal), number)

    def delay(self, seconds):
        if self.in_task:
            self.task_delay_steps.append(self.regs.get(STEP, 0))
            self.ms += float(seconds) * 1000
            return
        if self.dead:
            raise Stop
        self.delays += 1
        self.ms += float(seconds) * 1000
        if self.stop_pending:
            self.stop_pending = False
            self.regs[STOP] = 1
        self._advance(self._speed() * float(seconds))
        if self.operator:
            self.operator()
        if self.idle_ticks:
            self._tick_tasks()
        if self.regs.get(STATE) in (3, 4, 5):
            self.end_ticks += 1
        if self.delays >= self.limit or self.end_ticks >= 3:
            self.dead = True
            raise Stop

    # ---- платформа ----
    def servo_on(self):
        self.servo_calls.append((self.regs.get(GO, 0), len(self.movls)))
        if self.stop_at == ("servo", len(self.servo_calls)):
            self.regs[STOP] = 1
        if self.servo_fail:
            raise ValueError("servo alarm")

    def servo_off(self):
        self.servo_offs += 1

    def declare(self, number, name, x, y, z, r, *_rest):
        if self.point_fail:
            raise ValueError("Input wrong hand parameter!")
        self.declared += 1
        self.points[name] = self.points[int(number)] = [x, y, z, r]

    def write_point(self, point, key, value):
        far = self.far_write_ignored and ((key == "X" and value > 500) or (key == "Y" and value < -350))
        if not self.write_ignored and not far:
            self.points[point][("X", "Y", "Z", "RZ").index(key)] = value

    def read_point(self, point, key):
        return self.points[point][("X", "Y", "Z", "RZ").index(key)]

    def multitask(self, first, *others):
        self.tasks = list(others)
        first()

    def aux_add(self, first, *others):
        self.aux = [first]
        self.tasks = list(others)

    def aux_tasks(self):
        if self.aux_restart:
            self.run_task(self.aux[0])
            if self.regs.get(STATE) in (3, 5):
                self.delay(0.01)
        else:
            self.aux[0]()

    def set_override(self, value):
        self.override = value
        self.overrides += 1
        if self.tick_on_override:  # планировщик отдал задачам тик на самом вызове Override
            self._tick_tasks()
        if self.stop_at == ("speed", self.overrides):  # STOP пришёл прямо перед командой хода
            self.regs[STOP] = 1

    def _install(self) -> None:
        self.start = list(self.pos)
        self.lua.execute(LUA_HELPERS)
        g = self.lua.globals()
        self.run_task = g["__run"]
        g.ReadModbus = self.read
        g.WriteModbus = self.write
        g.MultiReadModbus = self.multi_read
        g.print = lambda *a: self.prints.append(" ".join(str(x) for x in a))
        g.TimerOn = self.timer_on
        g.TimerRead = g["__wrap_timer"](self.timer_read)
        g.DELAY = g["__wrap_delay"](self.delay)
        g.RobotX = lambda: self._coordinate(0)
        g.RobotY = lambda: self._coordinate(1)
        g.RobotZ = lambda: self._coordinate(2)
        g.RobotRZ = lambda: self._coordinate(3)
        g.RobotHand = lambda: 0
        g.SetGlobalPoint = self.declare
        g.WritePoint = self.write_point
        g.ReadPoint = self.read_point
        g.MovL = self.movl
        g.PASS = lambda: "PASS"
        g.PassMode = lambda *_a: None
        g.SetOverlapDistance = lambda _v: None
        g.Override = self.set_override
        for name in ("SpdL", "AccL", "DecL", "SpdJ", "AccJ", "DecJ"):
            g[name] = lambda _v: None
        g.MotionStop = self.motion_stop
        g.MultiTask = self.multitask
        g.AuxTasksAdd = self.aux_add
        g.AuxTasks = self.aux_tasks
        g.RobotServoOn = self.servo_on
        g.RobotServoOff = self.servo_off

    # ---- прогон ----
    def run(self, program: str, *, go: bool = True, source: str | None = None) -> Fake:
        if go:
            previous = self.operator

            def press() -> None:
                if self.regs.get(STATE) == 1 and not self.regs.get(GO):
                    self.regs[GO] = 1
                if previous:
                    previous()

            self.operator = press
        try:
            self.lua.execute(source or (HERE / program).read_text(encoding="utf-8"))
        except Exception:
            if not self.dead:
                raise
        return self

    def block(self) -> list[int]:
        return [self.regs.get(0x1600 + i, 0) for i in range(256)]

    def report(self, probe: int, grows: bool | None = True) -> tuple[dict, str]:
        rows, lines = motion_read.analyse(probe, self.block(), grows)
        return dict(rows), "\n".join(lines)


def offsets(fake: Fake) -> list[list[float]]:
    return [[round(t - s, 2) for t, s in zip(m["target"], START)] for m in fake.movls]


# =====================  БЕЗОПАСНОСТЬ  =========================================
@pytest.mark.parametrize("program", PROGRAMS)
def test_nothing_moves_before_go(program):
    fake = Fake()
    for addr in range(0x1600, 0x1700):
        fake.regs[addr] = 0x5A5A  # мусор прошлого прогона, включая GO и STOP
    fake.limit = 300
    fake.run(program, go=False)
    assert fake.regs[0x1600] == NUMBER[program]
    assert (fake.regs[STATE], fake.regs[GO], fake.regs[STOP]) == (1, 0, 0)
    assert fake.movls == []
    assert fake.motion_stops == []
    assert fake.servo_calls == []  # до GO серво не трогаем
    assert fake.pos == [413.9, -277.6, -70.0, 45.0]
    assert fake.regs[HB] > 0


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize("case", ["raises", "missing"])
def test_servo_that_does_not_switch_on_refuses_without_motion(program, case):
    fake = Fake()
    if case == "raises":
        fake.servo_fail = True
    else:
        fake.lua.globals().RobotServoOn = None
    fake.limit = 600
    fake.run(program)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, 14)
    assert fake.movls == []
    assert fake.pos == list(START)


@pytest.mark.parametrize("program", PROGRAMS)
def test_servo_on_once_after_go_before_first_move_and_left_on(program):
    fake = Fake().run(program)
    assert fake.movls
    assert fake.servo_calls == [(1, 0)]
    assert fake.servo_offs == 0


@pytest.mark.parametrize("program", PROGRAMS)
def test_stop_during_servo_on_issues_no_move(program):
    fake = Fake()
    fake.stop_at = ("servo", 1)
    fake.run(program)
    assert len(fake.servo_calls) == 1
    assert fake.movls == []


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize(
    "case, reason", [("no_pose", 1), ("near_limit", 2), ("point", 3), ("moved", 6), ("stop_before_go", 8)]
)
def test_refuses_without_pose_or_near_reach_limit(program, case, reason):
    fake = Fake(pose=(500.0, -300.0, -70.0, 45.0) if case == "near_limit" else START)
    fake.pose_fail = case == "no_pose"
    fake.point_fail = case == "point"
    if case == "moved":
        fake.operator = lambda: fake.pos.__setitem__(0, 420.0) if fake.regs.get(STATE) == 1 else None
    if case == "stop_before_go":
        fake.operator = lambda: fake.regs.__setitem__(STOP, 1) if fake.regs.get(STATE) == 1 else None
    fake.limit = 300
    fake.run(program)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, reason)
    assert fake.movls == []
    assert fake.servo_calls == []  # отказавшая проба серво не включает
    if case in ("no_pose", "near_limit"):
        assert fake.declared == 0  # SetGlobalPoint у вытянутой руки не зовётся


@pytest.mark.parametrize(
    "program, count, speeds, x_max",
    [(X4, 472, {10, 20}, 40.0), (X5, 4, {5, 10}, 40.0), (X6, 16, {10}, 12.3)],
)
def test_targets_stay_in_envelope_and_speed_cap(program, count, speeds, x_max):
    fake = Fake().run(program)
    assert fake.regs[STATE] == 3
    assert len(fake.movls) == count
    assert {m["override"] for m in fake.movls} == speeds
    for dx, dy, dz, drz in offsets(fake):
        assert abs(dx) <= 50 and abs(dy) <= 50 and abs(dz) <= 50 and abs(drz) <= 3
    assert max(o[0] for o in offsets(fake)) == x_max
    assert fake.farthest <= 50
    assert not any(m["in_task"] for m in fake.movls)  # движение только из f1
    assert (fake.project_error, fake.range_errors) == (None, [])
    assert fake.regs[RETURN] == 1 or fake.regs[RETURN] == 5
    assert fake.pos == pytest.approx([413.9, -277.6, -70.0, 45.0], abs=0.05)


@pytest.mark.parametrize(
    "program, moment, number, idle",
    [
        (X4, "move", 1, True),
        (X4, "tail", 1, False),
        (X4, "move", 5, True),
        (X4, "tail", 5, False),
        (X4, "call", 30, True),  # PASS-отрезок первой цепочки
        (X4, "tail", 72, False),  # хвост первой цепочки
        (X5, "move", 1, True),
        (X5, "tail", 1, False),
        (X5, "move", 3, True),
        (X6, "move", 3, True),
        (X6, "tail", 3, False),
        (X6, "move", 4, True),  # возврат между строками
        (X7, "move", 1, True),  # пробный ход
        (X7, "move", 3, True),  # недостижимый MovL
        (X7, "tail", 3, True),
    ],
)
def test_stop_during_move_and_settle_issues_no_further_move(program, moment, number, idle):
    options = {"ticks_per_move": 100, "unreach": "early" if moment == "tail" else "moves"} if program == X7 else {}
    fake = Fake(idle_ticks=idle, **options)
    fake.stop_at = (moment, number)
    fake.run(program)
    assert len(fake.movls) == number  # ни одной команды хода после стопа, возврата тоже нет
    assert number in fake.motion_stops
    if moment == "move":
        assert number in fake.stops_during  # остановили сам ход, а не после возврата MovL
    if (program, moment) == (X7, "move"):
        assert fake.farthest < 11  # пробный ход 10 мм; остановил STOP сразу, а не сторож на 50 мм
    assert fake.queue == []
    assert (fake.regs[STATE], fake.regs[STOPPED], fake.regs[RETURN]) == (3, 1, 2)


@pytest.mark.parametrize(
    "program, number, issued",
    [(X4, 1, 0), (X4, 2, 1), (X4, 23, 22), (X5, 1, 0), (X5, 3, 2), (X6, 1, 0), (X6, 2, 1), (X7, 1, 0), (X7, 2, 1)]
    + [(X7, 3, 2)],
)
def test_stop_right_before_command_is_honoured(program, number, issued):
    fake = Fake(unreach="returns")
    fake.stop_at = ("speed", number)  # STOP между установкой скорости и MovL: задачи тика не получают
    fake.run(program)
    assert len(fake.movls) == issued
    assert (fake.regs[STATE], fake.regs[STOPPED], fake.regs[RETURN]) == (3, 1, 2)


def test_stop_in_tail_is_seen_by_f1_itself_and_arm_stops_short():
    fake = Fake(idle_ticks=False, tail=3.0)
    fake.stop_at = ("tail", 1)
    fake.run(X4)
    # цель X+20 мм, возврат MovL за 3 мм; после стопа в хвосте рука до цели не доехала
    assert 16.9 <= fake.pos[0] - 413.9 < 19.0


@pytest.mark.parametrize("number, short_of", [(1, 9.5), (3, 11.5)])  # пробный ход (цель 10 мм), недостижимый (13 мм)
def test_x7_stop_in_tail_is_seen_by_f1_itself(number, short_of):
    fake = Fake(unreach="early", ticks_per_move=100)
    fake.operator = lambda: setattr(fake, "idle_ticks", False) if fake.regs.get(STATE) == 2 else None
    fake.stop_at = ("tail", number)
    fake.run(X7)
    assert number in fake.motion_stops
    assert (len(fake.movls), fake.regs[STOPPED], fake.regs[RETURN]) == (number, 1, 2)
    assert fake.farthest < short_of  # остановлена в хвосте, а не после того как доехала


def test_dead_f2_task_stops_the_run():
    fake = Fake()

    def broken(*_args):
        raise ValueError("MultiReadModbus сломан")

    fake.lua.globals().MultiReadModbus = broken
    fake.run(X4)
    assert len(fake.movls) == 122  # 2 + 20 + 50 (цепочка без чтения) + 50 (на её финале f2 падает)
    assert (fake.regs[STATE], fake.regs[REASON], fake.regs[STOPPED], fake.regs[RETURN]) == (5, 12, 3, 2)


# =====================  ПРОБЫ  ================================================
def test_x4_counts_ticks_markers_and_chain_variants():
    fake = Fake().run(X4)
    rows, text = fake.report(4)
    assert (rows["idle_task2"], rows["idle_task3"]) == ("100", "100")
    assert (rows["s2_move_f2"], rows["s2_move_f3"]) == ("4", "4")
    assert [rows[f"s3_{n}"] for n in ("moves", "enter", "exit", "cut", "f1_saw_inside")] == ["20", "80", "80", "0", "0"]
    assert [rows[f"s6_{i}_words"] for i in range(9)] == ["0", "30", "60"] * 3
    assert [rows[f"s6_{i}_reads"] for i in range(9)] == ["0", "4", "4"] * 3
    assert [rows[f"s6_{i}_f2_ticks"] for i in range(9)] == ["4"] * 9
    assert all(int(rows[f"s6_{i}_ms_return"]) > 0 for i in range(9))
    assert (fake.multi_reads.count(30), fake.multi_reads.count(60), len(fake.multi_reads)) == (12, 12, 24)
    assert fake.chain_writes == []  # внутри PASS-цепочки в Modbus никто не пишет
    assert "S6, f2 читает 60 слов: до возврата MovL" in text


def test_x4_reports_calls_cut_at_move_end():
    fake = Fake(cut=True).run(X4)
    rows, text = fake.report(4)
    assert [rows[f"s3_{n}"] for n in ("enter", "exit", "cut", "f1_saw_inside")] == ["80", "60", "20", "20"]
    assert "входов без выхода 20 из 80" in text


def test_x4_deaf_f2_stops_after_first_move():
    fake = Fake(move_ticks=False).run(X4)
    rows, text = fake.report(4)
    assert len(fake.movls) == 2  # ход туда и назад, S3 и S6 не начинались
    assert rows["s3_code"] == "не дошли"
    assert "S3 и S6 пропущены" in text


def test_x5_marks_step_before_risky_calls():
    fake = Fake().run(X5)
    rows, _ = fake.report(5)
    assert [m["step"] for m in fake.movls] == [41, 45, 51, 45]
    assert [o[0] for o in offsets(fake)] == [10.0, 0.0, 40.0, 0.0]
    assert set(fake.task_timer_steps) == {80, 90}  # внутри задачи — только под своими STEP
    assert (fake.task_timer_steps[0], fake.task_timer_steps.count(90)) == (80, 2)
    assert fake.task_delay_steps == [90]  # DELAY в задаче — после STEP 90
    assert (rows["move0_code"], rows["move0_task2"], rows["move0_task3"]) == ("замерено", "4", "4")
    assert (rows["while_code"], rows["while_f1_ticks"], rows["while_task3"]) == ("замерено", "0", "0")
    assert int(rows["while_ms"]) == 200
    assert rows["delay_code"] == "замерено"
    assert 300 <= int(rows["delay_ms"]) <= 301  # DELAY(0.3) в задаче


def test_x5_deaf_task_skips_long_move():
    fake = Fake(move_ticks=False).run(X5)
    rows, _ = fake.report(5)
    assert [o[0] for o in offsets(fake)] == [10.0, 0.0]
    assert rows["move1_code"] == "пропущен"
    assert rows["move1_task2"] == "не измерено"


def test_x5_restarted_f1_does_not_move_again():
    fake = Fake(aux_restart=True)
    fake.limit = 2000
    fake.run(X5)
    assert len(fake.movls) == 1
    assert (fake.regs[STATE], fake.regs[REASON]) == (5, 11)


LIVE = (437.0, -266.9, 0.0, -62.8)  # поза аварии x6 на VRC: Z=0 — верхний предел


def test_x6_targets_differ_from_start_only_in_x():
    fake = Fake(pose=LIVE).run(X6)
    assert len(fake.movls) == 16
    for move in fake.movls:
        assert all(abs(move["target"][k] - LIVE[k]) < 1e-9 for k in (1, 2, 3)), move["target"]
    assert [round(m["target"][0] - LIVE[0], 2) for m in fake.movls[::2]] == [2, 10, 12.3, 0.35] * 2


def test_x6_builds_target_with_x_only():
    fake = Fake()
    for name in ("Y", "Z", "RZ"):
        fake.lua.globals()[name] = None
    fake.run(X6)
    assert (fake.regs[STATE], len(fake.movls)) == (3, 16)


def test_x6_unsettled_row_is_invalid():
    good = Fake().run(X6)
    rows, text = good.report(6)
    assert [m["pass"] for m in good.movls[::2]] == [False] * 4 + [True] * 4
    assert (rows["row1_commanded"], rows["row1_reached"], rows["row1_diff"]) == ("423.9", "423.9", "0.0")
    assert [rows[f"row{i}_code"] for i in range(8)] == ["действительна"] * 8
    assert "Смещения по Y, Z и RZ: не измерено" in text
    assert "RZ °" not in text and "X/Y/Z" not in text and "изменились" not in text

    bad = Fake(jitter_after=5).run(X6)  # 5-й MovL — строка 3: поза дрожит
    rows, text = bad.report(6)
    assert rows["row2_code"] == "поза не успокоилась, строка недействительна"
    assert (rows["row2_reached"], rows["row2_diff"]) == ("не измерено", "не измерено")
    assert rows["row3_code"] == "не дошли"
    assert len(bad.movls) == 5  # дальше и в старт не двигаемся
    assert bad.regs[RETURN] == 3
    assert "X(+12.3) без PASS: не измерено" in text


def test_x6_report_keeps_sign_of_negative_x():
    rows, text = Fake(pose=(-413.9, 277.6, -70.0, -45.0)).run(X6).report(6)
    assert (rows["row1_commanded"], rows["row1_reached"], rows["row1_diff"]) == ("-403.9", "-403.9", "0.0")
    assert [rows[f"row{i}_code"] for i in range(8)] == ["действительна"] * 8
    assert "изменились" not in text


def test_x6_report_warns_if_other_axes_moved():
    fake = Fake()
    fake.twist = 1.0
    _, text = fake.run(X6).report(6)
    assert "ВНИМАНИЕ: изменились Y/Z/RZ" in text


@pytest.mark.parametrize(
    "scale, twist, moves, low, high",
    [
        (10, 0, 3, 50, 56),  # строка 2: X(10) стала 100 мм — сработал порог 50 мм
        (30, 0, 1, 50, 56),  # строка 1: X(2) стала 60 мм — тот же порог
        (1, 30, 1, 9, 16),  # платформа крутит RZ на 30 градусов — сработал порог 10 градусов
    ],
)
def test_x6_envelope_guard_stops_if_platform_scales_offsets(scale, twist, moves, low, high):
    fake = Fake(offset_scale=scale, ticks_per_move=40)
    fake.twist = float(twist)
    fake.run(X6)
    assert len(fake.movls) == moves
    assert (fake.regs[STOPPED], fake.regs[RETURN]) == (2, 2)
    if twist:
        assert low < abs(fake.pos[3] - START[3]) < high
    else:
        assert low < fake.farthest < high


def test_reader_x6_plan_and_prompt_say_x_only():
    shown, prompts = [], []

    def ask(prompt):
        prompts.append(prompt)
        return ""

    link = Link({0x1600: 6, STATE: 1, 0x1610: 1})
    with pytest.raises(motion_read.ReaderError):
        motion_read.cmd_go(link, 6, ask=ask, out=shown.append, sleep=lambda _s: None)
    plan = " ".join(shown)
    assert "только по X" in plan and "Y, Z и RZ" in plan and "НЕ мерятся" in plan
    assert "только по X" in prompts[0]
    assert link.writes == []


@pytest.mark.parametrize(
    "behaviour, outcome, watchdog, returned, moves, phrase",
    [
        ("moves", 1, 1, 2, 3, "не измерено: ход прерван — сторож"),
        ("raise", 2, 0, 5, 3, "бросил ошибку Lua"),
        ("returns", 1, 0, 5, 3, "вернулся без ошибки"),
        ("early", 1, 0, 1, 4, "вернулся без ошибки"),
    ],
)
def test_x7_watchdog_stops_and_records_outcome(behaviour, outcome, watchdog, returned, moves, phrase):
    fake = Fake(unreach=behaviour, ticks_per_move=100).run(X7)
    rows, text = fake.report(7)
    assert [o[0] for o in offsets(fake)[:2]] == [10.0, 0.0]  # пробный ход и назад
    goal = fake.movls[2]["target"]
    assert math.hypot(goal[0], goal[1]) == pytest.approx(700, abs=0.01)
    assert goal[2:] == [-70.0, 45.0]
    assert goal[0] / goal[1] == pytest.approx(413.9 / -277.6)
    assert (fake.movls[2]["override"], fake.movls[2]["step"]) == (5, 70)
    assert {m["override"] for m in fake.movls} == {5}
    assert (fake.regs[STATE], fake.regs.get(0x1619, 0), fake.regs.get(0x161A, 0)) == (3, outcome, watchdog)
    assert (fake.regs[RETURN], len(fake.movls)) == (returned, moves)
    assert phrase in text
    assert fake.points["GL_PROBE"][:2] == pytest.approx([413.9, -277.6])  # точка 81 снова в старте
    assert (fake.project_error, fake.range_errors) == (None, [])
    assert fake.farthest < 56
    if watchdog:
        assert fake.farthest > 50
        assert 3 in fake.motion_stops
        assert "вернулся без ошибки" not in text
        assert rows["movl_outcome"] == "не измерено"
        assert "Сторож остановил ход" in text
        assert float(rows["max_from_start_mm"]) > 50
    if behaviour == "raise":
        assert "target out of range" in text


def test_x7_pc_stop_is_not_a_result():
    fake = Fake(ticks_per_move=100)
    fake.stop_at = ("move", 3)  # STOP с ПК на первых миллиметрах недостижимого хода
    fake.run(X7)
    rows, text = fake.report(7)
    assert "не измерено: ход прерван — STOP с ПК" in text
    assert "вернулся без ошибки" not in text
    assert rows["movl_outcome"] == "не измерено"
    assert fake.points["GL_PROBE"][:2] == pytest.approx([413.9, -277.6])


def test_x7_refuses_without_tick_while_arm_part_way():
    fake = Fake(move_ticks=False).run(X7)  # f2 тикает в простое, но не во время MovL
    rows, text = fake.report(7)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, 13)
    assert [o[0] for o in offsets(fake)] == [10.0, 0.0]  # только пробный ход
    assert rows["canary"] == "тика на полпути не было"
    assert "ход в недостижимую точку не выдавался" in text


def test_x7_travel_without_ticks_is_reported_unsupervised():
    fake = Fake(deaf_unreach=True, ticks_per_move=100).run(X7)
    rows, text = fake.report(7)
    assert fake.farthest > 150  # рука ушла к радиусу 700, пока f2 молчала
    assert "Во время MovL уход НЕ контролировался" in text
    assert "Сторож остановил ход" not in text
    assert rows["watchdog"] == "ушла дальше 50 мм (уже после возврата MovL)"


def test_x7_settle_loop_watch_catches_the_tail():
    fake = Fake(deaf_unreach=True, unreach="tail_far", ticks_per_move=100).run(X7)
    assert 50 < fake.farthest < 56  # поймал watch() в цикле доезда, а не после него
    assert (fake.regs.get(0x161A, 0), fake.regs[STOPPED], fake.regs[RETURN]) == (1, 2, 2)


def test_x7_hang_shows_place_and_is_not_called_a_result():
    fake = Fake(unreach="hang").run(X7)
    assert (fake.regs[STATE], fake.regs[STEP], fake.regs.get(0x1619, 0)) == (2, 70, 0)
    rows, text = fake.report(7, grows=False)
    assert rows["movl_outcome"] == "не вернулся"
    assert "MovL не вернулся и ошибку не бросил" in text
    assert "проект стоит" in text
    assert rows["movl_ms"] == "не дошли"


def test_x7_no_move_without_written_point_or_live_watchdog():
    fake = Fake()
    fake.write_ignored = True  # не пишется даже точка пробного хода
    fake.run(X7)
    assert (fake.regs[STATE], fake.regs[REASON], fake.movls) == (4, 7, [])

    far = Fake()
    far.far_write_ignored = True  # не пишется только точка на радиусе 700
    far.run(X7)
    _, text = far.report(7)
    assert len(far.movls) == 2  # пробный ход и назад, недостижимого нет
    assert far.regs[0x1618] == 2
    assert "ход не выдавался" in text

    deaf = Fake(idle_ticks=False).run(X7)
    assert (deaf.regs[STATE], deaf.regs[REASON], deaf.movls) == (4, 10, [])


@pytest.mark.parametrize("program", [X4, X5])
def test_tick_on_override_is_not_proof_of_ticks_in_motion(program):
    fake = Fake(move_ticks=False, tick_on_override=True).run(program)
    assert [o[0] for o in offsets(fake)][1:] == [0.0]  # пробный ход и назад, дальше ничего
    assert len(fake.movls) == 2


# =====================  ПОДДЕЛКА КАК VRC  =====================================
def test_fake_task_error_stops_the_whole_project():
    fake = Fake()
    program = """
    function f1()
      pcall(function() MovL("P") end)
      WriteModbus(0x1608, "W", 7)
      while true do DELAY(0.01) end
    end
    function f2() error("boom") end
    SetGlobalPoint(81, "P", 423.9, -277.6, -70, 45, 0)
    MultiTask(f1, f2)
    """
    fake.run("inline", go=False, source=program)
    assert "boom" in fake.project_error
    assert 0x1608 not in fake.regs  # после ошибки задачи программа ничего не пишет


@pytest.mark.parametrize(
    "program, marker, line",
    [
        (X6, "    guard()" + chr(10) + "  end)", 'if M6_moving then error("boom") end'),
        (X7, "    watch()" + chr(10) + "  end)", 'if M7_moving then error("boom") end'),
    ],
)
def test_task_body_error_is_latched_and_stops_the_run(program, marker, line):
    source = (HERE / program).read_text(encoding="utf-8")
    assert source.count(marker) == 1
    fake = Fake().run(program, source=source.replace(marker, f"    {line}{chr(10)}{marker}"))
    assert fake.project_error is None  # тело f2 под pcall: проект жив, стоп защёлкнут
    assert (fake.regs[STATE], fake.regs[REASON], fake.regs[STOPPED], len(fake.movls)) == (5, 12, 3, 1)


@pytest.mark.parametrize("program", [X4, X5, X7])
def test_russian_error_text_survives_signed_write_range(program):
    fake = Fake()
    fake.write_ignored = True  # сверка точки даёт русский текст: байты >= 0x8000
    fake.run(program)
    _, text = fake.report(NUMBER[program])
    assert "ожидалось" in text
    assert fake.range_errors == []


# =====================  КЛИЕНТ ПК  ============================================
class Link:
    def __init__(self, regs: dict[int, int] | None = None, fail_from: int | None = None) -> None:
        self.regs = regs or {}
        self.writes: list[tuple[int, int]] = []
        self.beat = 0
        self.fail_from = fail_from

    def read(self, addr: int, count: int = 1) -> list[int]:
        if self.fail_from is not None and addr >= self.fail_from and count > 1:
            raise motion_read.ReaderError("связь оборвалась")
        if (addr, count) == (HB, 1):
            self.beat += 1
            return [self.beat]
        return [self.regs.get(addr + i, 0) for i in range(count)]

    def write(self, addr: int, value: int) -> None:
        self.writes.append((addr, value))


class Still(Link):
    """Heartbeat меняет только тест, а не каждое чтение, как у Link."""

    def read(self, addr: int, count: int = 1) -> list[int]:
        return [self.regs.get(addr + i, 0) for i in range(count)]


def read_report(monkeypatch, tmp_path, link, probe, sleep):
    monkeypatch.setattr(motion_read, "REPORTS", tmp_path)
    folder = motion_read.cmd_read(link, probe, sleep=sleep)
    return json.loads((folder / "report.json").read_text(encoding="utf-8"))


def read_frozen(monkeypatch, tmp_path, probe, step, state=2, hb_later=0, step_later=0):
    """Heartbeat за первую секунду не растёт; за долгое ожидание программа может уйти дальше."""
    link = Still({0x1600: probe, STATE: state, STEP: step, HB: 1000})
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if seconds > 5:
            link.regs[HB] += hb_later
            link.regs[STEP] += step_later

    return slept, read_report(monkeypatch, tmp_path, link, probe, sleep)


@pytest.mark.parametrize("hb_later, step_later", [(40, 1), (40, 0), (0, 1)])
def test_reader_busy_then_continues_is_not_called_stopped(monkeypatch, tmp_path, hb_later, step_later):
    slept, data = read_frozen(monkeypatch, tmp_path, 4, 61, hb_later=hb_later, step_later=step_later)
    assert slept == [1.0, 10.0]
    assert not any("в аварии" in line for line in data["summary"])
    assert data["summary"][0] == f"Состояние: идёт, STEP {61 + step_later}."
    assert data["stalled_10s"] is False


@pytest.mark.parametrize(
    "probe, step, moving",
    [
        (4, 61, True),
        (4, 90, False),
        (4, 55, False),
        (5, 41, True),
        (5, 90, False),
        (6, 122, True),
        (6, 101, False),
        (7, 70, True),
        (7, 71, False),
    ],
)
def test_reader_same_heartbeat_and_step_after_wait_is_called_stopped(monkeypatch, tmp_path, probe, step, moving):
    slept, data = read_frozen(monkeypatch, tmp_path, probe, step)
    assert slept == [1.0, 10.0]
    first = data["summary"][0]
    assert "стоит или в аварии" in first and f"STEP {step}" in first and "10 с" in first
    assert ("ход" in first.lower()) is moving
    assert ("не вернулся" in first) is moving
    assert data["stalled_10s"] is True


@pytest.mark.parametrize("state", [0, 1, 3, 4, 5])
def test_reader_waits_only_for_a_frozen_running_probe(monkeypatch, tmp_path, state):
    slept, data = read_frozen(monkeypatch, tmp_path, 4, 20, state=state)
    assert slept == [1.0]
    assert not any("в аварии" in line for line in data["summary"])


def test_reader_does_not_wait_when_heartbeat_grows(monkeypatch, tmp_path):
    slept = []
    read_report(monkeypatch, tmp_path, Link({0x1600: 4, STATE: 2, STEP: 61}), 4, slept.append)
    assert slept == [1.0]


def test_x6_alarm_inside_move_is_reported_as_stopped(monkeypatch, tmp_path):
    fake = Fake()
    fake.alarm_at = 3  # строка 2: вызов не вернулся, как на VRC
    fake.run(X6)
    assert (fake.regs[STATE], fake.regs[STEP]) == (2, 122)
    slept = []
    data = read_report(monkeypatch, tmp_path, Still(fake.regs), 6, slept.append)
    assert slept == [1.0, 10.0]
    first = data["summary"][0]
    assert "стоит или в аварии" in first and "STEP 122" in first and "Ход этого STEP не вернулся" in first
    assert data["fields"]["row0_code"] == "действительна" and data["fields"]["row1_code"] == "не дошли"


@pytest.mark.parametrize("probe", [4, 5, 6, 7])
def test_reader_one_second_sample_alone_is_not_an_alarm(probe):
    regs = [0] * 256
    regs[0], regs[1], regs[2] = probe, 2, 41
    assert not any("в аварии" in line for line in motion_read.analyse(probe, regs, False)[1])
    assert "стоит или в аварии" in motion_read.analyse(probe, regs, False, stalled=True)[1][0]
    for state in (1, 3):
        regs[1] = state
        assert not any("в аварии" in line for line in motion_read.analyse(probe, regs, False, stalled=True)[1])


@pytest.mark.parametrize(
    "probe, program, runs",
    [(4, X4, [{}]), (5, X5, [{}]), (6, X6, [{}]), (7, X7, [{}, {"unreach": "early"}])],
)
def test_reader_move_steps_match_the_programs(probe, program, runs):
    seen = set()
    for kwargs in runs:
        seen |= {move["step"] for move in Fake(**kwargs).run(program).movls}
    assert motion_read.MOVE_STEPS[probe] == seen


def test_reader_host_fixed_and_yes_required(monkeypatch):
    assert (motion_read.HOST, motion_read.PORT) == ("127.0.0.1", 504)
    seen = []

    class Client:
        def __init__(self, host, port, timeout):
            seen.append((host, port))

        def connect(self):
            return True

    monkeypatch.setattr(extra_read, "ModbusTcpClient", Client)
    motion_read.ModbusLink()
    assert seen == [("127.0.0.1", 504)]
    for argv in (["--host", "10.0.0.1", "stop"], ["go", "x4", "--host", "10.0.0.1"], ["go", "x4", "--yes"]):
        with pytest.raises(SystemExit):
            motion_read.build_parser().parse_args(argv)

    waiting = {0x1600: 4, STATE: 1, 0x1610: 1}

    def eof(_prompt):
        raise EOFError

    for answer in (lambda _p: "y", lambda _p: "", lambda _p: "YES", lambda _p: "да", eof):
        link = Link(dict(waiting))
        with pytest.raises(motion_read.ReaderError):
            motion_read.cmd_go(link, 4, ask=answer, out=lambda _s: None, sleep=lambda _s: None)
        assert link.writes == []

    link, shown = Link(dict(waiting)), []
    motion_read.cmd_go(link, 4, ask=lambda _p: "yes", out=shown.append, sleep=lambda _s: None)
    assert link.writes == [(0x1605, 0), (0x1606, 0), (0x1604, 1)]  # GO последним
    assert any("до +40 мм" in line for line in shown)
    assert any("сама включит серво" in line and "не выключит" in line for line in shown)
    assert "серво" in motion_read.REASONS[14]

    for regs in ({0x1600: 6, STATE: 1}, {0x1600: 4, STATE: 3}, {0x1600: 4, STATE: 1, STOP: 1}):
        link = Link(regs)
        with pytest.raises(motion_read.ReaderError):
            motion_read.cmd_go(link, 4, ask=lambda _p: "yes", out=lambda _s: None, sleep=lambda _s: None)
        assert link.writes == []

    link = Link()
    motion_read.cmd_stop(link)
    assert link.writes == [(0x1607, 1)]


ABSENT = ("не дошли", "не измерено")


@pytest.mark.parametrize("probe", [4, 5, 6, 7])
def test_reader_unobserved_is_not_a_number(probe):
    regs = [0] * 256
    regs[0], regs[1], regs[2] = probe, 2, 5
    rows, lines = motion_read.analyse(probe, regs, True)
    for name, value in rows:
        if name not in ("probe_id", "state", "step"):
            assert value in ABSENT, (name, value)
    assert len(lines) > 1
    for line in lines[1:]:
        assert any(mark in line for mark in ABSENT), line

    rows, lines = motion_read.analyse(probe, [None] * 256, None)
    assert [value for _name, value in rows] == ["не измерено", "не измерено"]
    regs[0] = 3  # чужой блок: поля не разбираются
    rows, lines = motion_read.analyse(probe, regs, True)
    assert [name for name, _value in rows] == ["probe_id", "step"]


def test_reader_writes_report_when_connection_drops(monkeypatch, tmp_path):
    monkeypatch.setattr(motion_read, "REPORTS", tmp_path)
    link = Link({0x1600: 4, STATE: 2}, fail_from=0x163C)  # первый кусок прочитан, второй — нет
    folder = motion_read.cmd_read(link, 4, sleep=lambda _s: None)
    data = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert data["summary"][0].startswith("СВЯЗЬ: отчёт неполный.")
    assert data["fields"]["idle_task2"] == "не дошли"
    assert data["fields"]["s6_0_words"] == "не измерено"
    assert (folder / "report.md").exists()

    monkeypatch.setattr(motion_read.time, "strftime", lambda _f: "later")
    folder = motion_read.cmd_read(None, 7)
    data = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert "нет соединения с 127.0.0.1:504" in data["summary"][0]
    assert data["fields"] == {"probe_id": "не измерено", "step": "не измерено"}


def test_reports_live_next_to_the_probes():
    assert motion_read.REPORTS == HERE / "reports"
