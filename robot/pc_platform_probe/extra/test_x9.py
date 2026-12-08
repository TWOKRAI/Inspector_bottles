"""Пробу x9 «большие движения» гоняет настоящий ``x9_cycle.lua`` на подделке и настоящий клиент.

Робот исполняется в своём потоке строго по очереди с клиентом: ``sleep`` клиента — это шаги робота,
часы клиента — часы подделки. Скорость руки = 500 мм/с × Override, системные регистры обновляются
раз в 30 мс, суставы считаются обратной задачей по позе и RobotHand. Поведение контроллера это НЕ
доказывает.

Прогнать клиент вручную по подделке: ``Fake().start()`` и ``drive(fake, tmp_path, monkeypatch)``.
"""

from __future__ import annotations

import contextlib
import csv
import importlib
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("lupa")  # раньше запрета: без lupa файл пропускается и не должен менять чужой прогон
HERE = Path(__file__).resolve().parent

# =====================  СЕТЕВОЙ ЗАПРЕТ  =======================================
# 08.12.2026 один тест этого файла подключился к живой VRC на 504 и записал STOP. Поэтому запрет —
# белый список: можно только 127.0.0.1 и порт поддельного сервера этого же прогона. Дочерние
# процессы тесты x9 не запускают, поэтому их запуск запрещён целиком (иначе запрет в них не действует).
# Хук стоит ДО импорта кода проб и включён по умолчанию: импорт, сборка и все тесты этого файла.
# Молчит он только пока идёт тест ДРУГОГО файла (общий прогон папки: у x8 и dry_run свои серверы).
ALLOWED_PORTS: set[int] = set()  # пуст, пока тест не поднял свой сервер
VIOLATIONS: list[str] = []
AT_IMPORT: list[tuple[bool, list[int]]] = []  # (запрет действовал, белый список) при импорте x9_read
OWN_TESTS = Path(__file__).name + "::"
NET_EVENTS = frozenset({"socket.connect", "socket.sendto", "socket.sendmsg"})
SPAWN_EVENTS = frozenset(
    {"subprocess.Popen", "_winapi.CreateProcess", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile"}
)


class NetworkForbidden(AssertionError):
    """Тест пошёл туда, куда ему нельзя. Не OSError: pymodbus такое не глотает."""


def _own_server(address: object) -> bool:
    return (
        isinstance(address, tuple)
        and len(address) == 2
        and address[0] == "127.0.0.1"
        and address[1] in ALLOWED_PORTS
        and address[1] not in (502, 504)
    )


def _armed() -> bool:
    current = os.environ.get("PYTEST_CURRENT_TEST", "")  # пусто при импорте и сборке
    return not current or OWN_TESTS in current


def network_hook(event: str, args: tuple) -> None:
    """Хук аудита: срабатывает в C до системного вызова, во всех потоках; исключение отменяет вызов."""
    if event in NET_EVENTS:
        address = args[1]
        if _own_server(address) or (event == "socket.sendmsg" and address is None):
            return
        what = f"{event} {address!r}"
    elif event in SPAWN_EVENTS:
        what = f"{event}: тесты x9 не запускают дочерние процессы"
    else:
        if event == "import" and args[0] == "x9_read":
            AT_IMPORT.append((_armed(), sorted(ALLOWED_PORTS)))
        return
    if not _armed():
        return
    VIOLATIONS.append(what)
    raise NetworkForbidden(what)


sys.addaudithook(network_hook)

sys.path.insert(0, str(HERE))
import extra_read  # noqa: E402
import x9_read  # noqa: E402

IMPORT_VIOLATIONS = list(VIOLATIONS)  # проглоченная при импорте попытка тоже не пропадёт
SOURCE = (HERE / "x9_cycle.lua").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def no_violations():
    VIOLATIONS.clear()
    yield
    seen = list(VIOLATIONS)
    VIOLATIONS.clear()
    ALLOWED_PORTS.clear()
    assert seen == [], f"тест пытался выйти за белый список: {seen}"  # даже если исключение проглотили


def test_network_guard_is_on_while_the_code_under_test_is_imported():
    assert AT_IMPORT[:1] == [(True, [])]  # хук уже стоял, был включён, белый список пуст
    assert IMPORT_VIOLATIONS == []


def test_network_guard_stands_down_only_while_another_files_test_runs(monkeypatch):
    # только события аудита, сокетов нет
    with monkeypatch.context() as patch:
        patch.delenv("PYTEST_CURRENT_TEST")  # так выглядят импорт и сборка
        with pytest.raises(NetworkForbidden):
            sys.audit("socket.connect", None, ("127.0.0.1", 504))
        patch.setenv("PYTEST_CURRENT_TEST", "robot/pc_platform_probe/extra/test_x8.py::test_a (call)")
        sys.audit("socket.connect", None, ("127.0.0.1", 65000))  # чужой тест: запрет молчит
        patch.setenv("PYTEST_CURRENT_TEST", "robot/pc_platform_probe/extra/test_x9.py::test_a (setup)")
        with pytest.raises(NetworkForbidden):
            sys.audit("socket.connect", None, ("127.0.0.1", 65000))
    VIOLATIONS.clear()


def test_network_guard_blocks_everything_but_own_fake_server():
    # сам тест безопасен и при сломанном запрете: чужие адреса — только событие аудита, без сокета;
    # настоящие сокеты — только к собственному слушателю на свободном порту
    assert _armed()
    addresses = [
        ("127.0.0.1", 504),
        ("127.0.0.1", 502),
        ("192.168.1.7", 502),  # настоящий робот: адрес по умолчанию в pc_probe.py
        ("localhost", 504),
        ("::1", 504, 0, 0),
        ("0.0.0.0", 504),
    ]
    for address in addresses:
        for event in sorted(NET_EVENTS):
            with pytest.raises(NetworkForbidden):
                sys.audit(event, None, address)
    for port in (502, 504):  # даже по ошибке внесённые в белый список
        ALLOWED_PORTS.add(port)
        with pytest.raises(NetworkForbidden):
            sys.audit("socket.connect", None, ("127.0.0.1", port))
    ALLOWED_PORTS.clear()
    for event in sorted(SPAWN_EVENTS):
        with pytest.raises(NetworkForbidden):
            sys.audit(event, "x")

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        server.settimeout(5)
        port = server.getsockname()[1]
        VIOLATIONS.clear()
        with socket.socket() as client, pytest.raises(NetworkForbidden):
            client.connect(("127.0.0.1", port))  # свой слушатель, но не в белом списке
        with socket.socket() as client, pytest.raises(NetworkForbidden):
            client.connect_ex(("127.0.0.1", port))
        with pytest.raises(NetworkForbidden):
            socket.create_connection(("127.0.0.1", port), timeout=1)
        with pytest.raises(NetworkForbidden):
            x9_read.Link(port)  # путь клиента x9: pymodbus исключение не глотает
        with pytest.raises(NetworkForbidden):
            subprocess.Popen([sys.executable, "-c", "pass"])
        assert len(VIOLATIONS) == 5, VIOLATIONS
        VIOLATIONS.clear()
        ALLOWED_PORTS.add(port)  # в белом списке — соединяется
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            server.accept()[0].close()
    assert VIOLATIONS == []


def edit(source: str, old: str, new: str) -> str:
    assert source.count(old) == 1, (source.count(old), old)
    return source.replace(old, new)


def flagged(value: str) -> str:
    """Поставляемый файл с заданным LIMITS_CONFIRMED; строка флага в нём ровно одна."""
    line = r"local LIMITS_CONFIRMED = (?:true|false)\n"
    source, count = re.subn(line, f"local LIMITS_CONFIRMED = {value}\n", SOURCE)
    assert count == 1, count
    return source


CONFIRMED, UNCONFIRMED = flagged("true"), flagged("false")


def limits(j1: float = 120, j2: float = 140, j4: float = 180, source: str = CONFIRMED) -> str:
    return edit(
        source, "local J1_LIM, J2_LIM, J4_LIM = 120, 140, 180", f"local J1_LIM, J2_LIM, J4_LIM = {j1}, {j2}, {j4}"
    )


STATE, STEP, GO, STOP = 0x1601, 0x1602, 0x1604, 0x1607
REASON, STOPPED, RETURN, TARGET = 0x1608, 0x1609, 0x160A, 0x1611
C_HALT, C_KIND, C_SEQ, C_ARG, C_SPD = 0x1623, 0x1624, 0x1625, 0x1626, 0x1627
HALTACK, DONE, CODE, R_HALT, R_OFF = 0x1636, 0x1638, 0x1639, 0x1650, 0x1660
PC_REGISTERS = {GO, STOP, C_HALT, C_KIND, C_SEQ, C_ARG, C_SPD}
START = (312.3, -134.8, -23.1, -51.0)  # поза приёмки
W, P1, P3 = (300.0, -100.0, -20.0), (420.0, -200.0, -20.0), (280.0, -220.0, -20.0)
OFFSETS = [(30, 0, 0, 0), (0, 30, 0, 0), (0, 0, -30, 0), (0, 0, 0, 20), (20, -20, -20, -15)]

# смещения X()/Y()/Z()/RZ(): «имя точки + смещения», как проверено x6
PRELUDE = """
local mt = {}
mt.__add = function(a, b)
  local out = setmetatable({dx = 0, dy = 0, dz = 0, dr = 0}, mt)
  for _, v in ipairs({a, b}) do
    if type(v) == "string" then out.name = v
    else
      out.name = out.name or v.name
      out.dx, out.dy, out.dz, out.dr = out.dx + v.dx, out.dy + v.dy, out.dz + v.dz, out.dr + v.dr
    end
  end
  return out
end
local function shift(key)
  return function(v)
    local t = {dx = 0, dy = 0, dz = 0, dr = 0}
    t[key] = v
    return setmetatable(t, mt)
  end
end
X, Y, Z, RZ = shift("dx"), shift("dy"), shift("dz"), shift("dr")
"""


class Stop(Exception):
    """Конец прогона подделки."""


class Fake:
    travel_gap_ms = 15.0
    brake = 1.5

    def __init__(self, *, pose=START, hand=0) -> None:
        self.lua = importlib.import_module("lupa.lua52").LuaRuntime(unpack_returned_tuples=True)
        self.regs: dict[int, int] = {}
        self.pos = list(pose)
        self.start_pose = list(pose)
        self.hand = hand
        self.queue: list[list[float]] = []
        self.points: dict[str, list[float]] = {}
        self.point_hands: list = []
        self.ms = 0.0
        self.override = 100
        self.overrides: list[int] = []
        self.tail = 2.0
        self.braking = False
        self.tasks: list = []
        self.task: str | None = None
        self.movls: list[dict] = []
        self.motion_stops: list[int] = []
        self.servo_calls = self.timer_calls = 0
        self.pose_fail = False
        self.stop_at: tuple[str, int] | None = None
        self.stopped_pos: list[float] | None = None
        self.freeze_at_movl = 0
        self.frozen = self.dead = self.closing = self.finished = False
        self.error: BaseException | None = None
        self.prints: list[str] = []
        self.pass_setup: list[tuple] = []
        self.link = Link(self)
        self._go, self._back = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._install()

    # ---- очередь: робот и клиент работают по одному ----
    def start(self, source: str = CONFIRMED) -> Fake:
        def main() -> None:
            try:
                self.lua.execute(PRELUDE)
                self.lua.execute(source)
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
            self.elapse(10)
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
        way = 500 * self.override / 100 * dt_ms / 1000
        while self.queue and way > 0:
            left = math.dist(self.pos, self.queue[0])
            if left <= way + 1e-9:
                self.pos = list(self.queue.pop(0))
                way -= left
                continue
            self.pos = [p + (t - p) * way / left for p, t in zip(self.pos, self.queue[0])]
            break

    def _tick_tasks(self) -> None:
        if self.dead:
            return
        for task in self.tasks:
            self.task = "f2"
            try:
                task()
            finally:
                self.task = None

    def delay(self, seconds) -> None:
        if self.dead:
            raise Stop
        self.elapse(float(seconds) * 1000)
        for _ in range(3):
            self._tick_tasks()
        self._yield()

    def resolve(self, target) -> tuple[str, list[float]]:
        if isinstance(target, str):
            return target, list(self.points[target])
        base = self.points[target["name"]]
        return "offset", [base[i] + target[key] for i, key in enumerate(("dx", "dy", "dz", "dr"))]

    def movl(self, target, option=None) -> None:
        if self.dead:
            return
        name, goal = self.resolve(target)
        number = len(self.movls) + 1
        self.movls.append(
            {
                "name": name,
                "target": goal,
                "from": list(self.pos),
                "busy": len(self.queue),
                "override": self.override,
                "pass": option == "PASS",
                "task": self.task,
            }
        )
        self.braking = False
        if self.stop_at == ("call", number):
            self._press_stop()
        if self.freeze_at_movl == number:
            self.frozen = True  # авария: дальше робот не отвечает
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
                self._press_stop()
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
        self.regs[int(addr)] = int(value) % 65536

    def coordinate(self, index: int):
        self.elapse(8.0)
        return None if self.pose_fail else self.pos[index]

    def servo_on(self) -> None:
        self.servo_calls += 1

    def declare(self, _number, name, x, y, z, r, hand, *_rest) -> None:
        self.points[name] = [x, y, z, r]
        self.point_hands.append(hand)

    def write_point(self, point, key, value) -> None:
        self.points[point][("X", "Y", "Z", "RZ").index(key)] = value

    def read_point(self, point, key):
        return self.points[point][("X", "Y", "Z", "RZ").index(key)]

    def set_override(self, value) -> None:
        self.override = value
        self.overrides.append(value)
        if self.stop_at == ("speed", len(self.overrides)):  # STOP пришёл прямо перед командой хода
            self._press_stop()

    def _press_stop(self) -> None:
        self.regs[STOP] = 1
        self.stopped_pos = list(self.pos)

    def multitask(self, first, *others) -> None:
        self.tasks = list(others)
        first()

    def timer_read(self):
        self.timer_calls += 1
        return int(self.ms)

    def _install(self) -> None:
        g = self.lua.globals()
        g.ReadModbus, g.WriteModbus = self.read_register, self.write_register
        g.print = lambda *a: self.prints.append(" ".join(str(x) for x in a))
        g.TimerRead = self.timer_read
        g.DELAY = self.delay
        for index, name in enumerate(("RobotX", "RobotY", "RobotZ", "RobotRZ")):
            g[name] = lambda i=index: self.coordinate(i)
        g.RobotHand = lambda: self.hand
        g.SetGlobalPoint, g.WritePoint, g.ReadPoint = self.declare, self.write_point, self.read_point
        g.MovL = self.movl
        g.PASS = lambda: "PASS"
        g.PassMode = lambda *a: self.pass_setup.append(a)
        g.SetOverlapDistance = lambda v: self.pass_setup.append((v,))
        g.Override = self.set_override
        for name in ("SpdL", "AccL", "DecL", "SpdJ", "AccJ", "DecJ"):
            g[name] = lambda _v: None
        g.MotionStop = self.motion_stop
        g.MultiTask = self.multitask
        g.RobotServoOn = self.servo_on

        def mov_p(*_a):
            raise RuntimeError("MovP в x9 запрещён")

        g.MovP = mov_p


class Link:
    """Modbus порта 504 глазами ПК. Пока клиент здесь, робот стоит."""

    def __init__(self, fake: Fake) -> None:
        self.fake = fake
        self.writes: list[tuple[int, int]] = []
        self.write_ms: list[float] = []
        self.system_reads: set[tuple[int, int]] = set()
        self.bias = [0.0] * 8  # добавка к X, Y, Z, RZ, J1..J4 в системных регистрах
        self._snapshot: list[float] = []
        self._at = -1e9

    def arm(self) -> list[float]:
        if self.fake.ms - self._at >= 30:  # регистры обновляются раз в 30 мс
            x, y, z, r = self.fake.pos
            bend = math.degrees(math.acos((x * x + y * y - 180000) / 180000))
            j2 = bend if self.fake.hand == 0 else -bend
            j1 = math.degrees(math.atan2(y, x)) - j2 / 2
            self._snapshot, self._at = [x, y, z, r, j1, j2, z, r - j1 - j2], self.fake.ms
        return [v + b for v, b in zip(self._snapshot, self.bias)]

    def _system(self) -> dict[int, int]:
        regs: dict[int, int] = {}
        addresses = (0x00F0, 0x00F2, 0x00F4, 0x00FA, 0x0168, 0x016A, 0x016C, 0x016E)
        for addr, value in zip(addresses, self.arm()):
            raw = round(value * 1000) & 0xFFFFFFFF
            regs[addr], regs[addr + 1] = raw & 0xFFFF, raw >> 16
        return regs

    def read(self, addr: int, count: int = 1) -> list[int]:
        self.fake.elapse(0.3)
        if addr < 0x1000:
            self.system_reads.add((addr, count))
        source = self._system() if addr < 0x1000 else self.fake.regs
        return [source.get(addr + i, 0) for i in range(count)]

    def write(self, addr: int, value: int) -> None:
        self.writes.append((addr, value))
        self.write_ms.append(self.fake.ms)
        self.fake.elapse(0.3)
        self.fake.regs[addr] = value & 0xFFFF


@pytest.fixture
def make():
    """Подделки закрываются после теста."""
    made: list[Fake] = []

    def build(cls: type = Fake, **kwargs):
        made.append(cls(**kwargs))
        return made[-1]

    yield build
    for item in reversed(made):
        item.close()


def drive(fake: Fake, tmp_path, monkeypatch, *, ask=lambda _p: "yes", sleep=None):
    """Настоящий клиент по подделке. Возврат: папка, дошёл ли, вывод, данные отчёта."""
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)
    out: list[str] = []
    folder, done = x9_read.run(fake.link, ask=ask, out=out.append, sleep=sleep or fake.advance, clock=fake.clock)
    data = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    return folder, done, "\n".join(out), data


def rows(folder: Path) -> list[dict[str, str]]:
    with (folder / "samples.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def go(fake: Fake) -> None:
    fake.link.write(GO, 1)
    fake.until(lambda: fake.regs.get(STATE) == 2)


def send(fake: Fake, kind: int, seq: int, arg: int = 0, spd: int = 0) -> None:
    for addr, value in ((C_ARG, arg), (C_SPD, spd), (C_KIND, kind), (C_SEQ, seq)):
        fake.link.write(addr, value)


def command(fake: Fake, kind: int, seq: int, arg: int = 0, spd: int = 0) -> None:
    send(fake, kind, seq, arg, spd)
    fake.until(lambda: fake.regs.get(DONE) == seq or fake.regs.get(STATE) != 2)


def part_done(fake: Fake, goal) -> float:
    """Доля пути W -> goal, пройденная рукой."""
    way = [g - a for g, a in zip(goal, W)]
    return sum((p - a) * v for p, a, v in zip(fake.pos, W, way)) / sum(v * v for v in way)


def refused(fake: Fake, reason: int, target: int | None = None) -> None:
    assert (fake.regs.get(STATE), fake.regs.get(REASON)) == (4, reason)
    if target is not None:
        assert fake.regs.get(TARGET) == target
    fake.link.write(GO, 1)  # GO после отказа ничего не меняет
    fake.advance(1.0)
    assert (fake.movls, fake.servo_calls) == ([], 0)
    assert fake.regs.get(STATE) == 4


def in_zone(target, start_rz: float) -> bool:
    x, y, z, r = target
    return 250 <= x <= 450 and -250 <= y <= 100 and -80 <= z <= -10 and abs(r - start_rz) <= 20 + 1e-9


# =====================  REDS  =================================================
def test_every_target_and_segment_checked_before_any_motion(make):
    # смещённая цель C0 + (0,0,−36,0) ниже зоны: отказ с номером цели 12
    shifted = edit(CONFIRMED, "{0, 0, -30, 0}", "{0, 0, -36, 0}")
    fake = make().start(shifted)
    refused(fake, 22, 12)
    assert fake.points == {}  # отказ раньше объявления точек
    # |J2| на концах не больше 126.1, внутри отрезка P3 -> BIN доходит до 127.6
    fake = make().start(limits(j2=127))
    refused(fake, 23, 8)
    assert make().start(limits(j2=128)).regs[STATE] == 1
    # D: ход в P3 из любой точки W -> P1. Здесь за предел выходит только этот веер
    fan = edit(limits(j2=128.4), "{420, -200}", "{250, 90}")
    refused(make().start(fan), 23, 6)
    # стартовая поза проверяется и по суставам (цель 0)
    refused(make(pose=(250.0, 0.0, -20.0, 0.0)).start(limits(j2=129)), 23, 0)


def test_offsets_stay_in_zone_and_limits_with_either_sign(make):
    assert [tuple(map(int, m)) for m in re.findall(r"\{(-?\d+), (-?\d+), (-?\d+), (-?\d+)\}", SOURCE)][:5] == OFFSETS
    assert "local CHECK_STEP = 10 " in SOURCE  # шаг проверки отрезка, мм
    flipped = edit(
        CONFIRMED,
        "{{30, 0, 0, 0}, {0, 30, 0, 0}, {0, 0, -30, 0}, {0, 0, 0, 20}, {20, -20, -20, -15}}",
        "{{-30, 0, 0, 0}, {0, -30, 0, 0}, {0, 0, 30, 0}, {0, 0, 0, -20}, {-20, 20, 20, 15}}",
    )
    assert make().start(flipped).regs[STATE] == 1  # цель в зоне и при обратном знаке смещения


@pytest.mark.parametrize(
    "pose, hand, reason",
    [
        (START, None, 15),
        (START, -1, 15),
        (START, 2, 15),
        ((249.9, -100.0, -20.0, 0.0), 0, 20),
        ((450.1, -100.0, -20.0, 0.0), 0, 20),
        ((300.0, -250.1, -20.0, 0.0), 0, 20),
        ((300.0, 100.1, -20.0, 0.0), 0, 20),
        ((300.0, -100.0, -80.1, 0.0), 0, 20),
        ((300.0, -100.0, -9.9, 0.0), 0, 20),
        ((300.0, -100.0, -20.0, 150.1), 0, 21),
        ((300.0, -100.0, -20.0, -150.1), 0, 21),
    ],
)
def test_start_pose_hand_and_zone_refusals(make, pose, hand, reason):
    refused(make(pose=pose, hand=hand).start(), reason)
    # то же, если поза или рука испортились между Run и GO
    fake = make().start()
    assert fake.regs[STATE] == 1
    fake.pos, fake.hand = list(pose), hand
    fake.link.write(GO, 1)
    fake.advance(1.0)
    assert (fake.regs[STATE], fake.regs[REASON]) == (4, reason)
    assert (fake.movls, fake.servo_calls) == ([], 0)


def test_go_is_refused_when_pose_moved_or_unreadable_or_stopped(make):
    moved = make().start()
    moved.pos[0] += 5.0
    moved.link.write(GO, 1)
    moved.advance(1.0)
    assert (moved.regs[STATE], moved.regs[REASON]) == (4, 6)
    blind = make()
    blind.pose_fail = True
    blind.start()
    refused(blind, 1)
    early = make().start()
    early.link.write(STOP, 1)
    early.link.write(GO, 1)
    early.advance(1.0)
    assert (early.regs[STATE], early.regs[REASON]) == (4, 8)
    for fake in (moved, early):
        assert (fake.movls, fake.servo_calls) == ([], 0)
    idle = make().start()
    send(idle, 1, 1)
    idle.advance(2.0)
    assert (idle.regs[STATE], idle.movls, idle.servo_calls) == (1, [], 0)  # без GO ничего


def test_shipped_file_is_confirmed_with_limits_inside_the_data_sheet(make):
    # паспорт Delta DRS60L6SS2BN005: J1 ±133, J2 ±153, J4 ±360; в пробе пределы нарочно уже
    assert "local LIMITS_CONFIRMED = true\n" in SOURCE
    declared = re.findall(r"^local J1_LIM, J2_LIM, J4_LIM = (.+)$", SOURCE, re.M)
    assert declared == ["120, 140, 180"]
    assert all(float(v) <= sheet for v, sheet in zip(declared[0].split(","), (133, 153, 360), strict=True))
    assert make().start(SOURCE).regs[STATE] == 1  # ждёт GO: отказа 24 нет


def test_joint_limits_j1_j2_j4_and_unconfirmed_flag_refuse(make):
    refused(make().start(UNCONFIRMED), 24)  # false по-прежнему: ни движения, ни серво
    for low in (limits(j1=70), limits(j2=100), limits(j4=60)):
        refused(make().start(low), 23)
    assert make().start(CONFIRMED).regs[STATE] == 1
    # обе локтевые конфигурации: каждый из этих пределов нарушает только ОДНА из них
    refused(make().start(limits(j4=100)), 23)  # RZ −51: только конфигурация J2 > 0
    refused(make(pose=(*START[:3], 40.0)).start(limits(j4=100)), 23)  # RZ +40: только J2 < 0
    refused(make().start(limits(j1=85)), 23)  # J1: только J2 > 0


class DeafPoint(Fake):
    def declare(self, number, name, x, y, z, r, hand, *rest) -> None:
        super().declare(number, name, x, y + (1.0 if name == "GL_X9_4" else 0.0), z, r, hand, *rest)


def test_points_are_declared_with_start_hand_and_read_back(make):
    for hand in (0, 1):
        fake = make(hand=hand).start()
        assert fake.regs[STATE] == 1
        assert fake.point_hands == [hand] * 10
        assert fake.points["GL_X9_0"] == list(START)
    refused(make(cls=DeafPoint).start(), 3, 4)


def test_client_refuses_when_registers_disagree_with_model(make, monkeypatch, tmp_path):
    j1, j2 = x9_read.ik(312.3, -134.8)[1]
    good = [312.3, -134.8, -23.1, -51.0, j1, j2, -23.1, -51.0 - j1 - j2]
    program = good[:4]
    assert x9_read.model_mismatch(tuple(good), program) == []
    j1b, j2b = x9_read.ik(312.3, -134.8)[0]  # другая локтевая конфигурация тоже годится
    assert x9_read.model_mismatch((*program, j1b, j2b, -23.1, -51.0 - j1b - j2b), program) == []
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)

    def never(_prompt):
        raise AssertionError("до «yes» дойти не должно")

    words = {0: "регистр X", 1: "регистр Y", 2: "регистр Z", 3: "регистр RZ"}
    words |= {4: "J1", 5: "J1", 6: "J3", 7: "J4"}
    for index, word in words.items():
        near = list(good)
        near[index] += 0.4
        assert x9_read.model_mismatch(tuple(near), program) == [], index  # в допуске 0.5
        for bias in (0.6, -0.6):
            fake = make().start()
            fake.link.bias[index] = bias
            with pytest.raises(extra_read.ReaderError, match="GO не записан") as caught:
                x9_read.run(fake.link, ask=never, out=lambda _s: None, sleep=fake.advance, clock=fake.clock)
            assert word in str(caught.value), (index, bias, caught.value)
            assert fake.link.writes == [] and fake.servo_calls == 0

    # каждая из трёх суставных сверок сама по себе
    for index, word in ((4, "обратной задачей"), (6, "J3"), (7, "J4")):
        near = list(good)
        near[index] += 0.6
        assert any(word in text for text in x9_read.model_mismatch(tuple(near), program))

    # расхождение появилось, пока человек думал
    late = make().start()

    def spoil(_prompt):
        late.link.bias[6] = 2.0
        return "yes"

    with pytest.raises(extra_read.ReaderError, match="GO не записан"):
        x9_read.run(late.link, ask=spoil, out=lambda _s: None, sleep=late.advance, clock=late.clock)
    assert late.link.writes == []

    # рука не в покое
    shaking = make().start()
    original = shaking.link.arm
    shaking.link.arm = lambda: [v + shaking.ms / 2000 for v in original()]
    with pytest.raises(extra_read.ReaderError, match="не в покое"):
        x9_read.run(shaking.link, ask=never, out=lambda _s: None, sleep=shaking.advance, clock=shaking.clock)
    assert shaking.link.writes == []


def test_stop_latches_and_measure_stop_does_not(make):
    fake = make().start()
    go(fake)
    command(fake, 1, 1)
    # стоп замера: рука встала по дороге, программа идёт дальше и принимает команды
    send(fake, 6, 2, spd=10)
    fake.until(lambda: part_done(fake, P3) >= 0.5)
    fake.link.write(C_HALT, 1)
    fake.until(lambda: fake.regs.get(DONE) == 2)
    assert (fake.regs[CODE], fake.regs[HALTACK], fake.regs[R_HALT + 7]) == (1, 1, 1)
    assert fake.regs.get(STOPPED, 0) == 0 and fake.regs[STATE] == 2
    rest = [((fake.regs[R_HALT + 4 + i] + 0x8000) % 0x10000 - 0x8000) / 10 for i in range(3)]
    assert 0.45 * math.dist(W, P3) < math.dist(rest, W) < 0.75 * math.dist(W, P3)  # встала по дороге
    assert [m["name"] for m in fake.movls] == ["GL_X9_1", "GL_X9_6", "GL_X9_1"]
    issued = len(fake.movls)
    command(fake, 1, 3)
    assert fake.regs[CODE] == 1 and len(fake.movls) == issued  # уже в W: хода не нужно

    # вне замеряемого хода тот же счётчик ничего не останавливает
    send(fake, 2, 4, arg=1, spd=10)
    fake.until(lambda: len(fake.movls) == issued + 1)
    fake.advance(0.3)
    fake.link.write(C_HALT, 2)
    fake.until(lambda: fake.regs.get(DONE) == 4)
    assert fake.regs[CODE] == 1 and fake.regs[HALTACK] == 2
    assert len(fake.movls) == issued + 4

    # STOP: защёлка. Регистр вернули в 0 — всё равно ни одного MovL
    command(fake, 1, 5)
    send(fake, 6, 6, spd=10)
    fake.until(lambda: part_done(fake, P3) >= 0.5)
    fake.link.write(STOP, 1)
    fake.until(lambda: fake.regs.get(STOPPED) == 1)
    fake.link.write(STOP, 0)
    count = len(fake.movls)
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert (fake.regs[DONE], fake.regs[CODE], fake.regs[RETURN]) == (6, 3, 2)
    send(fake, 1, 7)
    fake.advance(3.0)
    assert len(fake.movls) == count and fake.queue == []
    assert part_done(fake, P3) < 0.8  # остановлена по дороге


def test_measure_stop_after_arrival_is_not_measured(make, tmp_path, monkeypatch):
    fake = make().start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 6, 2, spd=30)
    fake.until(lambda: len(fake.movls) == 2 and fake.queue == [])
    fake.link.write(C_HALT, 1)
    fake.until(lambda: fake.regs.get(DONE) == 2)
    assert (fake.regs[CODE], fake.regs[R_HALT + 7]) == (1, 2)

    late = make().start()
    monkeypatch.setattr(x9_read.MidStop, "__call__", lambda self, sample: None)
    _, done, out, data = drive(late, tmp_path, monkeypatch)
    assert done, out
    assert data["results"]["D"]["ms"] is None and [e["ms"] for e in data["results"]["E"]] == [None] * 6
    assert "смена цели на ходу — не измерено мс" in out


@pytest.mark.parametrize(
    "kind, args, stop_at, issued",
    [
        (2, {"arg": 1, "spd": 10}, ("call", 2), 2),  # посреди цикла: следующие отрезки не выдаются
        (2, {"arg": 2, "spd": 30}, ("move", 2), 2),
        (3, {}, ("call", 3), 3),  # цепочка PASS
        (4, {}, ("speed", 3), 2),  # прямо перед смещённым ходом
        (4, {}, ("speed", 4), 3),  # перед возвратом в C0
        (5, {}, ("speed", 2), 1),  # перед замеряемым ходом D
        (5, {}, ("move", 2), 2),
    ],
)
def test_stop_is_honoured_before_and_during_every_move(make, kind, args, stop_at, issued):
    fake = make()
    fake.stop_at = stop_at
    fake.start()
    go(fake)
    command(fake, 1, 1)  # MovL №1 и Override №1
    command(fake, kind, 2, **args)
    fake.until(lambda: fake.regs.get(STATE) == 3)
    fake.advance(1.0)
    assert len(fake.movls) == issued
    assert (fake.regs[STOPPED], fake.regs[RETURN]) == (1, 2)
    assert fake.queue == [] and fake.override == 10
    assert math.dist(fake.pos[:3], fake.stopped_pos[:3]) < 5  # рука встала там, а не доехала до цели


def test_stop_between_measure_stop_and_retarget_blocks_the_new_move(make):
    fake = make().start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 5, 2)
    fake.until(lambda: part_done(fake, P1) >= 0.5)
    fake.link.write(C_HALT, 1)
    fake.until(lambda: fake.motion_stops and fake.queue == [])
    fake.link.write(STOP, 1)
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert [m["name"] for m in fake.movls] == ["GL_X9_1", "GL_X9_2"]


def test_retarget_goes_to_new_target_inside_zone(make, tmp_path, monkeypatch):
    fake = make().start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert done, out
    names = [m["name"] for m in fake.movls]
    at = next(i for i in range(len(names) - 1) if names[i : i + 2] == ["GL_X9_2", "GL_X9_6"])
    first, second, third = fake.movls[at : at + 3]
    assert third["name"] == "GL_X9_1"
    assert second["target"][:3] == list(P3) and in_zone(second["target"], START[3])
    assert second["busy"] == 0 and (second["override"], first["override"]) == (10, 10)
    # новая цель выдана из покоя на середине W -> P1, а не после прихода в P1
    way = math.dist(W, P1)
    assert 0.45 * way < math.dist(second["from"][:3], W) < 0.75 * way
    got = data["results"]["D"]
    assert got["retargeted"] and got["ms"] > 0 and got["path_mm"] > 3

    # от фактической позы ход проверяется заново: рука вне зоны — MovL(P3) не командуется
    pushed = make().start()
    go(pushed)
    command(pushed, 1, 1)
    send(pushed, 5, 2)
    pushed.until(lambda: part_done(pushed, P1) >= 0.5)
    pushed.link.write(C_HALT, 1)
    pushed.until(lambda: pushed.motion_stops and pushed.queue == [])
    pushed.pos[2] = -5.0
    pushed.until(lambda: pushed.regs.get(DONE) == 2)
    assert pushed.regs[CODE] == 8 and [m["name"] for m in pushed.movls] == ["GL_X9_1", "GL_X9_2"]
    pushed.until(lambda: pushed.regs.get(STATE) == 5)


class BadOffset(Fake):
    """Приход смещённой цели с ошибкой по X (мм) на ходу №1 и по RZ на ходу №4."""

    error_x, error_rz = 0.5, -0.11

    def resolve(self, target):
        name, goal = super().resolve(target)
        if name == "offset" and not isinstance(target, str):
            if target["dx"] == 30:
                goal[0] += self.error_x
            if target["dr"] == 20:
                goal[3] += self.error_rz
        return name, goal


def test_offset_arrival_error_is_reported(make, tmp_path, monkeypatch):
    fake = make(cls=BadOffset).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert done, out  # расхождение в отчёте, прогон не рвётся
    got = data["results"]["C"]
    assert [r["in_tolerance"] for r in got] == [False, True, True, False, True]
    assert got[0]["error"] == pytest.approx([0.5, 0, 0, 0], abs=0.002)
    assert got[3]["error"] == pytest.approx([0, 0, 0, -0.11], abs=0.002)
    assert out.count("РАСХОДИТСЯ") >= 2 and "| +30, +0, +0, +0 | 0.5 |" in out

    near = make(cls=BadOffset)
    near.error_x, near.error_rz = 0.09, 0.0
    near.start()
    go(near)
    command(near, 1, 1)
    command(near, 4, 2)
    assert (near.regs[CODE], near.regs[R_OFF + 4]) == (1, 1)  # 0.09 — в допуске

    # смещение увело из зоны: прогон прерывается, измеренное остаётся в отчёте
    far = make(cls=BadOffset)
    far.error_x, far.error_rz = 130.0, 0.0
    far.start()
    go(far)
    command(far, 1, 1)
    command(far, 4, 2)
    assert far.regs[CODE] == 8 and len(far.movls) == 3

    other = make(cls=BadOffset)
    other.error_x = 121.0  # X 451: вне зоны на 1 мм — сторож ПК молчит, отказывает робот
    other.error_rz = 0.0
    other.start()
    _, done, out, data = drive(other, tmp_path, monkeypatch)
    assert not done and data["results"]["C"][0]["in_tolerance"] is False


def test_client_stops_on_leaving_zone_or_read_failure(make, tmp_path, monkeypatch):
    base = x9_read.Sample(0, 0, 350, -100, -45, 0, 0, 0, 0, 0)
    for field, low, high in (("x", 250, 450), ("y", -250, 100), ("z", -80, -10)):
        for value, bad in ((low - 2.9, False), (low - 3.1, True), (high + 2.9, False), (high + 3.1, True)):
            assert (x9_read.outside(base._replace(**{field: value})) is not None) is bad, (field, value)

    fake = make().start()
    original = fake.link.arm

    def leave() -> list[float]:
        values = original()
        if len(fake.movls) >= 3:
            values[2] = -83.5  # Z ушёл ниже зоны на 3.5 мм
        return values

    fake.link.arm = leave
    folder, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and "сторож" in out and "Z = -83.5" in out
    assert (STOP, 1) in fake.link.writes and fake.regs[STOPPED] == 1
    issued = len(fake.movls)
    fake.advance(2.0)
    assert len(fake.movls) == issued <= 4
    assert any(row["z"] == "-83.5" for row in rows(folder))

    broken = make().start()
    read = broken.link.read

    def fail(addr: int, count: int = 1):
        if addr == 0x0168 and len(broken.movls) == 3:
            raise extra_read.ReaderError("чтение 0x0168×8: timeout")
        return read(addr, count)

    broken.link.read = fail
    folder, done, out, data = drive(broken, tmp_path, monkeypatch)
    assert not done and "0x0168" in out and (STOP, 1) in broken.link.writes
    broken.advance(1.0)
    assert len(broken.movls) == 3 and broken.regs[STOPPED] == 1
    assert len(rows(folder)) > 5


class F1Breaks(Fake):
    """Пауза f1 при ещё движущейся руке (не раньше третьего хода) бросает ошибку, один раз."""

    broke = False

    def delay(self, seconds) -> None:
        if not self.broke and len(self.movls) >= 3 and self.queue and not self.task:
            self.broke = True
            raise RuntimeError("f1 boom")
        super().delay(seconds)


def test_f1_failure_during_motion_calls_motion_stop(make):
    fake = make(cls=F1Breaks).start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 2, 2, arg=1, spd=10)
    fake.until(lambda: fake.regs.get(STATE) == 5)
    assert fake.broke and fake.motion_stops == [5] and fake.override == 10
    assert len(fake.movls) == 5


@pytest.mark.parametrize("how", ["ctrl_c", "ctrl_c_again", "stall", "unexpected", "stop_button", "f1_error"])
def test_stop_written_samples_saved_position_printed_on_any_abort(make, tmp_path, monkeypatch, how):
    fake = make(cls=F1Breaks if how == "f1_error" else Fake)
    if how == "stall":
        fake.freeze_at_movl = 3
    if how == "stop_button":
        fake.stop_at = ("move", 3)
    fake.start()
    sleep = fake.advance
    fired: list[int] = []
    if how in ("ctrl_c", "ctrl_c_again"):

        def sleep(seconds: float) -> None:
            fake.advance(seconds)
            if len(fake.movls) >= 3 and (how == "ctrl_c_again" or not fired):
                fired.append(1)
                raise KeyboardInterrupt

        write = fake.link.write
        failed: list[int] = []

        def interrupted(addr: int, value: int) -> None:
            if how == "ctrl_c_again" and addr == STOP and not failed:  # второй Ctrl+C во время записи STOP
                failed.append(1)
                raise KeyboardInterrupt
            write(addr, value)

        fake.link.write = interrupted
    if how == "unexpected":
        monkeypatch.setattr(x9_read, "halt_result", lambda _s: (_ for _ in ()).throw(ValueError("непредвиденное")))
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)
    out: list[str] = []

    def call():
        try:
            return x9_read.run(fake.link, ask=lambda _p: "yes", out=out.append, sleep=sleep, clock=fake.clock)
        except KeyboardInterrupt:  # иначе pytest оборвал бы всю сессию вместо красного теста
            pytest.fail("Ctrl+C вышел из run: STOP и отчёт не гарантированы")

    if how == "unexpected":
        with pytest.raises(ValueError):
            call()
        folder = next(tmp_path.iterdir())
    else:
        folder, done = call()
        assert not done
    text = "\n".join(out)
    assert (STOP, 1) in fake.link.writes and "STOP записан." in text
    assert "ПРОГОН ПРЕРВАН" in text and x9_read.SERVO_WARNING in text
    assert "Рука: X " in text
    assert len(rows(folder)) > 5
    assert json.loads((folder / "report.json").read_text(encoding="utf-8"))["completed"] is False
    assert "Рука: X " in (folder / "report.md").read_text(encoding="utf-8")


def test_position_is_printed_even_when_it_cannot_be_read_again(make, tmp_path, monkeypatch):
    fake = make().start()
    read = fake.link.read
    lost: list[int] = []

    def fail(addr: int, count: int = 1):
        if addr == 0x00F0 and (lost or len(fake.movls) == 2):
            lost.append(1)
            raise extra_read.ReaderError("чтение 0x00F0×12: timeout")
        return read(addr, count)

    fake.link.read = fail
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert not done and "Рука: X " in out and "последний отсчёт" in out


def test_client_needs_yes_and_local_host(make, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)
    for answer in ("", "y", "no", "YES", "да", None):
        fake = make().start()

        def ask(_prompt, answer=answer):
            if answer is None:
                raise EOFError
            return answer

        with pytest.raises(extra_read.ReaderError, match="нужно набрать yes"):
            x9_read.run(fake.link, ask=ask, out=lambda _s: None, sleep=fake.advance, clock=fake.clock)
        assert fake.link.writes == [] and fake.servo_calls == 0

    def forbidden(*_a, **_k):
        raise AssertionError("к сети не обращаться")

    monkeypatch.setattr(x9_read, "ModbusLink", forbidden)
    monkeypatch.setattr(x9_read, "Link", forbidden)
    for host in ("192.168.1.5", "localhost", "0.0.0.0", "127.0.0.2"):
        for cmd in ("run", "stop"):
            assert x9_read.main([cmd, "--host", host]) == 1
            assert "запрещён" in capsys.readouterr().err
    assert extra_read.HOST == "127.0.0.1"
    assert list(tmp_path.iterdir()) == []


def test_stop_is_written_when_the_go_write_itself_fails(make, tmp_path, monkeypatch):
    fake = make().start()
    write = fake.link.write

    def lost(addr: int, value: int) -> None:
        write(addr, value)
        if addr == GO:  # запись дошла, ответ потерян
            raise extra_read.ReaderError("запись 0x1604: timeout")

    fake.link.write = lost
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert not done and (STOP, 1) in fake.link.writes and x9_read.SERVO_WARNING in out
    fake.advance(1.0)
    assert fake.movls == []


def test_stop_command_writes_stop_to_the_local_robot(make, monkeypatch, capsys):
    fake = make().start()
    fake.link.close = lambda: None
    monkeypatch.setattr(x9_read, "Link", lambda: fake.link)
    assert x9_read.main(["stop"]) == 0
    assert fake.link.writes == [(STOP, 1)] and "STOP записан" in capsys.readouterr().out


def test_client_refuses_a_program_that_is_not_waiting(make, monkeypatch, tmp_path):
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)
    for source, text in ((UNCONFIRMED, "пределы осей не подтверждены"), (limits(j4=60), "номер цели")):
        fake = make().start(source)
        with pytest.raises(extra_read.ReaderError, match=text):
            x9_read.run(fake.link, ask=lambda _p: "yes", out=lambda _s: None, sleep=fake.advance, clock=fake.clock)
        assert fake.link.writes == []
    frozen = make().start()
    frozen.frozen = True  # программа не крутится: heartbeat стоит
    with pytest.raises(extra_read.ReaderError, match="heartbeat"):
        x9_read.run(frozen.link, ask=lambda _p: "yes", out=lambda _s: None, sleep=frozen.advance, clock=frozen.clock)
    assert frozen.link.writes == []


# =====================  УРОКИ x8 (DESIGN 6)  ==================================
class FastPc(Fake):
    """Сразу после STATE=2 управление уходит ПК: он успевает прислать команду."""

    def write_register(self, addr, typ, value) -> None:
        super().write_register(addr, typ, value)
        if int(addr) == STATE and value == 2:
            self._yield()


def test_command_sent_right_after_state_running_is_not_lost(make):
    fake = make(cls=FastPc).start()
    go(fake)
    command(fake, 1, 1)
    assert fake.regs[DONE] == 1 and fake.regs[CODE] == 1


class HomeError(Fake):
    """Ход в стартовую точку кончается с ошибкой по X. None — ход не выполняется совсем."""

    miss: float | None = None

    def movl(self, target, option=None) -> None:
        if target == "GL_X9_0":
            if self.miss is None:
                self.movls.append({"name": target, "target": list(self.points[target])})
                return
            self.points["GL_X9_0"][0] = self.start_pose[0] + self.miss
        super().movl(target, option)


@pytest.mark.parametrize("miss, returned", [(0.04, 1), (0.07, 4), (None, 4)])
def test_return_is_confirmed_by_pose_not_by_calm(make, miss, returned):
    fake = make(cls=HomeError)
    fake.miss = miss
    fake.start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 9, 2)
    fake.until(lambda: fake.regs.get(STATE) in (3, 5))
    assert fake.regs[RETURN] == returned
    assert fake.regs[STATE] == (3 if returned == 1 else 5)


def test_lost_return_is_not_done_for_the_client(make, tmp_path, monkeypatch):
    fake = make(cls=HomeError).start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and data["completed"] is False
    assert "рука НЕ в старте" in out and "вернуться не вышло" in out


def test_client_does_not_trust_the_return_code_alone(make, tmp_path, monkeypatch):
    fake = make().start()
    write = fake.link.write

    def drift(addr: int, value: int) -> None:
        if addr == C_KIND and value == 9:
            fake.link.bias[0] = 0.3  # робот говорит «вернулся», регистры показывают другое
        write(addr, value)

    fake.link.write = drift
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert fake.regs[RETURN] == 1
    assert not done and data["completed"] is False and "по регистрам рука не в старте" in out


def test_end_without_motion_reports_already_at_start(make):
    fake = make().start()
    go(fake)
    send(fake, 9, 1)
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert (fake.regs[RETURN], fake.movls) == (5, [])


class IdleMovL(Fake):
    """MovL без ошибки и без движения (выключенное серво)."""

    deaf_from = 2

    def movl(self, target, option=None) -> None:
        if len(self.movls) + 1 >= self.deaf_from:
            self.movls.append({"name": target, "override": self.override})
            self.elapse(1.0)
            return
        super().movl(target, option)


@pytest.mark.parametrize("kind, args", [(1, {}), (2, {"arg": 1, "spd": 10}), (3, {}), (5, {}), (6, {"spd": 10})])
def test_arm_that_does_not_move_aborts(make, kind, args):
    fake = make(cls=IdleMovL)
    fake.deaf_from = 1 if kind == 1 else 2
    fake.start()
    go(fake)
    if kind != 1:
        command(fake, 1, 1)
    command(fake, kind, 2, **args)
    assert fake.regs[CODE] == 7
    fake.until(lambda: fake.regs.get(STATE) == 5)
    assert fake.regs[RETURN] == 6


def test_offset_that_does_not_move_aborts(make):
    fake = make(cls=IdleMovL)
    fake.deaf_from = 3
    fake.start()
    go(fake)
    command(fake, 1, 1)
    command(fake, 4, 2)
    assert fake.regs[CODE] == 7 and len(fake.movls) == 3


class NoStop(Fake):
    def motion_stop(self) -> None:
        self.motion_stops.append(len(self.movls))


def test_stop_that_does_not_stop_aborts(make):
    fake = make(cls=NoStop).start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 6, 2, spd=10)
    fake.until(lambda: part_done(fake, P3) >= 0.4)
    fake.link.write(C_HALT, 1)
    fake.until(lambda: fake.regs.get(DONE) == 2)
    assert fake.regs[CODE] == 6 and len(fake.movls) == 2
    fake.until(lambda: fake.regs.get(STATE) == 5)


class Shaking(Fake):
    shake = False
    _flip = 1

    def coordinate(self, index: int):
        value = super().coordinate(index)
        if self.shake and index == 0:
            self._flip = -self._flip
            return value + 0.2 * self._flip
        return value


def test_arm_that_does_not_settle_aborts(make):
    fake = make(cls=Shaking).start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 2, 2, arg=1, spd=30)
    fake.until(lambda: len(fake.movls) == 5)
    fake.shake = True
    fake.until(lambda: fake.regs.get(DONE) == 2, limit_s=120)
    assert fake.regs[CODE] == 4
    fake.until(lambda: fake.regs.get(STATE) == 5)
    assert (fake.regs[RETURN], len(fake.movls)) == (3, 5)


def test_command_is_refused_when_arm_is_not_where_expected(make):
    fake = make().start()
    go(fake)
    command(fake, 2, 1, arg=1, spd=10)  # цикл начинается с W, а рука в старте
    assert (fake.regs[CODE], fake.movls) == (5, [])


class BadStopRegister(Fake):
    broken = False

    def read_register(self, addr, typ):
        if self.broken and int(addr) == STOP:
            return None
        return super().read_register(addr, typ)


class F2Dies(Fake):
    """Один раз на ходу портит счётчик f2: следующий такт f2 падает с ошибкой."""

    die = False

    def _tick_tasks(self) -> None:
        if self.die and self.queue:
            self.die = False
            self.lua.execute("M9_hb2 = nil")  # из потока робота
        super()._tick_tasks()


def test_f2_failure_during_motion_stops_the_arm(make):
    fake = make(cls=F2Dies).start()
    go(fake)
    command(fake, 1, 1)
    send(fake, 2, 2, arg=1, spd=10)
    fake.until(lambda: len(fake.movls) == 2)
    fake.die = True
    fake.until(lambda: fake.regs.get(STATE) == 5)
    assert fake.regs[STOPPED] == 3 and fake.regs[REASON] == 12 and fake.motion_stops
    assert len(fake.movls) == 2 and math.dist(fake.pos[:3], P1) > 50


def test_unreadable_stop_register_counts_as_stop(make):
    fake = make(cls=BadStopRegister).start()
    go(fake)
    send(fake, 1, 1)
    fake.until(lambda: len(fake.movls) == 1)
    fake.broken = True
    fake.until(lambda: fake.regs.get(STATE) == 3)
    assert fake.regs[STOPPED] == 1 and fake.motion_stops and len(fake.movls) == 1


def test_f2_failure_before_go_refuses_with_own_reason(make):
    class Broken(Fake):
        def multitask(self, first, *_others) -> None:
            self.lua.execute("M9_task_err = 'boom'")
            super().multitask(first)

    fake = make(cls=Broken).start()
    fake.link.write(GO, 1)
    fake.advance(0.5)
    refused(fake, 12)


def test_override_values_and_speeds_are_limited(make):
    fake = make().start()
    go(fake)
    command(fake, 1, 1)
    command(fake, 6, 2, spd=100)  # чужая скорость не проходит
    assert fake.regs[CODE] == 2 and set(fake.overrides) <= {10, 30} and len(fake.movls) == 1


# =====================  ПРИЁМКА И ЧИСЛА  ======================================
def test_full_run_from_acceptance_pose_ends_at_start(make, tmp_path, monkeypatch):
    fake = make().start()
    folder, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert done, out
    assert fake.regs[STATE] == 3 and fake.regs[RETURN] == 1
    assert fake.pos == pytest.approx(list(START), abs=1e-6) and fake.queue == []
    assert len(fake.movls) == 64
    for move in fake.movls:
        assert in_zone(move["target"], START[3]), move
        assert move["override"] in (10, 30) and move["task"] is None
    assert set(fake.overrides) == {10, 30} and fake.override == 10
    assert (fake.timer_calls, fake.servo_calls) == (0, 1)
    # возвраты и подходы — 10 %; 30 % только в частях на 30
    assert fake.movls[0]["override"] == 10 and fake.movls[-1]["override"] == 10
    assert [m["pass"] for m in fake.movls].count(True) == 3

    # возвраты 10 %; A на 10 и 30; E: ход на своей скорости, возврат на 10
    assert [m["override"] for m in fake.movls[1:6]] == [10] * 5
    assert [m["override"] for m in fake.movls[16:21]] == [30] * 4 + [10]
    assert [m["override"] for m in fake.movls[-13:-1]] == [10, 10] * 3 + [30, 10] * 3
    assert all(m["override"] == 10 for m in fake.movls if m["name"] in ("GL_X9_0", "GL_X9_1"))
    assert fake.pass_setup == [("DISTANT", "PLON"), (5,)]
    chain = [m for m in fake.movls if m["pass"]]
    assert [m["name"] for m in chain] == ["GL_X9_2", "GL_X9_4", "GL_X9_6"] and {m["override"] for m in chain} == {30}

    # поза с ПК: ровно два блока системных регистров, только чтение
    assert fake.link.system_reads == {(0x00F0, 12), (0x0168, 8)}

    # ПК пишет только свои регистры и никаких координат
    assert {a for a, _ in fake.link.writes} <= PC_REGISTERS
    assert all(0 <= v <= 30000 for _, v in fake.link.writes)

    results = data["results"]
    assert [r["label"] for r in results["A"]] == [f"A P{i} {s}%" for s in (10, 30) for i in (1, 2, 3)]
    for row in [*results["A"], results["B"]]:
        assert row["duration_s"] > 0 and row["deviation_mm"] < 0.01, row
    assert results["A"][0]["duration_s"] > 2 * results["A"][3]["duration_s"] > 0
    assert results["A"][0]["spans"]["z"] == pytest.approx([-70.0, -20.0], abs=2.0)  # регистры раз в 30 мс
    assert all(r["in_tolerance"] for r in results["C"]) and len(results["C"]) == 5
    assert [r["label"] for r in results["other"]] == ["C", "D"] + [f"E {s}% №{i}" for s in (10, 30) for i in (1, 2, 3)]
    assert all(r["deviation_mm"] < 0.1 for r in results["other"])
    assert all(e["verdict"] == 1 and e["ms"] > 0 and 1 < e["path_mm"] < 30 for e in results["E"]), results["E"]
    for e in results["E"]:  # стоп по положению: рука увидела его на середине пути, на обеих скоростях
        assert 0.5 * math.dist(W, P3) <= math.dist(e["seen_at"], W) < 0.7 * math.dist(W, P3), e
    assert 250 <= data["spans"]["x"][0] and data["spans"]["x"][1] <= 450
    assert data["not_measured"] == [] and [r["missed"] for r in [*results["A"], results["B"]]] == [None] * 7
    # D: основная часть времени — собственное ожидание покоя, и это сказано
    assert 200 < results["D"]["standing_ms"] < results["D"]["ms"]
    assert f"из них {results['D']['standing_ms']} мс рука стояла" in out and "не задержка контроллера" in out
    assert "31–33 раза в секунду" in out and "За весь прогон: X " in out
    assert "Ожидаемое время прогона" in out and "В старте." in out

    # отсчёты непрерывны от записи GO до конца, с номером части
    samples = rows(folder)
    times = [float(r["perf_counter_s"]) for r in samples]
    go_ms = fake.link.write_ms[[a for a, _ in fake.link.writes].index(GO)]
    assert times[0] <= go_ms / 1000 + 1e-6  # в CSV шесть знаков
    assert max(b - a for a, b in zip(times, times[1:])) < 0.1
    assert float(samples[-1]["x"]) == pytest.approx(START[0], abs=0.001)
    labels = {r["label"] for r in samples}
    assert {"GO", "в W", "A P1 10%", "B 30%", "C", "D", "E 30% №3", "конец: возврат в старт"} <= labels
    assert (folder / "report.md").exists() and len(list(tmp_path.iterdir())) == 1


def synthetic(points: list[tuple[float, float, float, float]]) -> list[x9_read.Sample]:
    return [x9_read.Sample(t, 0, x, y, z, 0, 0, 0, 0, 0) for t, x, y, z in points]


def test_numbers_from_samples():
    still = [(0.0, 300, -100, -20), (0.1, 300, -100, -20)]
    move = [(0.2, 310, -100, -20), (0.3, 320, -100, -20), (0.4, 330, -100, -20)]
    rest = [(0.5, 330, -100, -20), (0.6, 330, -100, -20), (0.7, 330, -100, -20)]
    samples = synthetic(still + move + rest)
    assert x9_read.duration(samples) == pytest.approx(0.2)  # 0.2 -> 0.4
    assert x9_read.duration(samples[:-2]) is None  # неподвижный хвост короче 200 мс
    assert x9_read.duration(synthetic(still + [(0.5, 300, -100, -20)])) is None  # не двигалась
    assert x9_read.path_length(samples) == pytest.approx(30)
    assert x9_read.stop_numbers(samples[2:]) == (pytest.approx(200), pytest.approx(20))
    assert x9_read.stop_numbers(samples[2:5]) is None
    route = [(300, -100, -20), (320, -100, -20)]
    assert x9_read.deviation(samples, route) == pytest.approx(10)  # за концом отрезка
    side = synthetic([(0.0, 300, -100, -20), (0.1, 305, -97.5, -20), (0.2, 310, -96, -20)])
    assert x9_read.leave_numbers(side, (300, -100, -20), (420, -100, -20)) == (
        pytest.approx(200),
        pytest.approx(math.dist((300, -100), (305, -97.5)) + math.dist((305, -97.5), (310, -96))),
    )
    assert x9_read.leave_numbers(side[:2], (300, -100, -20), (420, -100, -20)) is None
    assert x9_read.at_rest(samples) and not x9_read.at_rest(samples[:5]) and not x9_read.at_rest(samples[-2:])


def test_at_home_is_checked_per_axis_with_rz():
    home = (312.3, -134.8, -23.1, -51.0)
    assert x9_read.at_home((312.39, -134.89, -23.19, -50.91), home)  # по 0.09 на каждой оси
    for axis in range(4):
        moved = list(home)
        moved[axis] += 0.11
        assert not x9_read.at_home(tuple(moved), home), axis


def test_default_clock_is_perf_counter():
    assert x9_read.run.__kwdefaults__["clock"] is time.perf_counter


def test_readme_warns_about_watchdog_and_recovery():
    text = (HERE / "README.md").read_text(encoding="utf-8")
    section = text[text.index("## VRC.9") :]
    for phrase in (
        "не защищает от предела оси",
        "0,15–0,2 с",
        "UF 0",
        "TF 0",
        "верните руку",
        "LIMITS_CONFIRMED",
        "uv run --no-project --with pymodbus==3.15.0 python robot/pc_platform_probe/extra/x9_read.py run" + chr(10),
        "uv run --no-project --with pymodbus==3.15.0 python robot/pc_platform_probe/extra/x9_read.py stop" + chr(10),
        "не должен ждать окна гейта",
        "без обёртки `machine_gate.sh`",
        "не проверен",
        "рука доедет всю текущую команду",
        "Нажмите Stop в DRAStudio",
        "Худший случай — часть C",
        "12 ходов `MovL` подряд",
        "сделает ещё 11",
        "у B число «от маршрута» остаётся",
    ):
        assert phrase in section, phrase
    assert "до четырёх отрезков" not in section
    assert ("heavy <сессия> " + chr(92) + chr(10)) not in section  # клиент не через обёртку гейта


# =====================  ПРАВКИ ПО РЕВЬЮ, КРУГ 1  ==============================
class DeadF2(Fake):
    """f2 перестаёт тикать после ``dead_from``-го MovL (0 — не тикает вовсе)."""

    dead_from = 0

    def _tick_tasks(self) -> None:
        if len(self.movls) < self.dead_from:
            super()._tick_tasks()


def test_client_requires_a_ticking_f2(make, tmp_path, monkeypatch):  # п.1
    monkeypatch.setattr(x9_read, "REPORTS", tmp_path)
    never = make(cls=DeadF2).start()
    late = make(cls=DeadF2)
    late.dead_from = 10**9
    late.start()

    def die_while_asking(_prompt):
        late.dead_from = 0
        return "yes"

    for fake, ask in ((never, lambda _p: "yes"), (late, die_while_asking)):
        with pytest.raises(extra_read.ReaderError, match="heartbeat f2"):
            x9_read.run(fake.link, ask=ask, out=lambda _s: None, sleep=fake.advance, clock=fake.clock)
        assert fake.link.writes == [] and fake.servo_calls == 0


def test_f2_dying_in_a_move_aborts_the_run(make, tmp_path, monkeypatch):  # п.1
    fake = make(cls=DeadF2)
    fake.dead_from = 3
    fake.start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and data["completed"] is False
    assert "heartbeat задачи f2 стоит" in out and (STOP, 1) in fake.link.writes
    assert len(fake.movls) == 3  # дальше отрезки не выданы: STOP читает и сама f1


def outage(fake: Fake, length_ms: float) -> None:
    """С третьего MovL связь пропадает на ``length_ms`` по часам подделки."""
    read, write = fake.link.read, fake.link.write
    lost: list[float] = []

    def check(what: str) -> None:
        if not lost and len(fake.movls) == 3:
            lost.append(fake.ms)
        if lost and fake.ms - lost[0] < length_ms:
            raise extra_read.ReaderError(f"{what}: нет связи")

    def bad_read(addr: int, count: int = 1) -> list[int]:
        check("чтение")
        return read(addr, count)

    def bad_write(addr: int, value: int) -> None:
        check("запись")
        write(addr, value)

    fake.link.read, fake.link.write = bad_read, bad_write


def test_stop_is_retried_until_the_link_returns(make, tmp_path, monkeypatch):  # п.2
    fake = make().start()
    outage(fake, 200)
    _, done, out, _ = drive(fake, tmp_path, monkeypatch)
    assert not done and "STOP записать НЕ удалось" in out and "STOP записан после восстановления связи" in out
    assert (fake.regs[STOP], fake.regs[STOPPED]) == (1, 1) and len(fake.movls) == 3
    assert math.dist(fake.pos[:3], fake.movls[2]["target"][:3]) > 10  # остановлена посреди хода

    dead = make().start()
    outage(dead, 1e9)
    _, done, out, _ = drive(dead, tmp_path, monkeypatch)
    assert not done and "STOP так и не записан" in out and "после восстановления" not in out


def test_standing_time_is_measured_from_samples():  # п.3
    move = [(0.0, 300, -100, -20), (0.05, 310, -100, -20)]
    rest = [(0.1, 320, -100, -20), (0.4, 320, -100, -20), (0.7, 320.04, -100, -20)]
    again = [(0.8, 321, -100, -20), (0.9, 330, -100, -20)]
    assert x9_read.standing_ms(synthetic(move + rest + again)) == pytest.approx(700)
    assert x9_read.standing_ms(synthetic(move + rest)) is None  # снова не поехала
    assert x9_read.standing_ms(synthetic(move)) is None  # и не стояла


def test_missed_vertices_follow_the_route_order():  # п.4
    route = [(0, 0, 0), (100, 0, 0), (100, 100, 0), (0, 0, 0)]

    def visit(*points):
        return synthetic([(float(i), x, y, 0) for i, (x, y) in enumerate(points)])

    full = visit((0, 0), (50, 0), (100, 5.9), (100, 100), (0, 0))
    assert x9_read.missed_vertices(full, route, 6.0) == []
    assert x9_read.missed_vertices(visit((0, 0), (100, 6.1), (100, 100), (0, 0)), route, 6.0) == [1]
    assert x9_read.missed_vertices(visit((0, 0), (100, 100), (100, 0), (0, 0)), route, 6.0) == [2]  # не по порядку
    assert x9_read.missed_vertices(visit((0, 0), (100, 0), (100, 100)), route, 6.0) == [3]
    assert x9_read.missed_vertices(visit((0, 0), (100, 100)), route, 6.0) == [1, 3]  # названы все


class SkipMove(Fake):
    """MovL в названные точки молча ничего не делает."""

    skip: tuple[tuple[str, str | None], ...] = ()

    def movl(self, target, option=None) -> None:
        if (target, option) in self.skip:
            self.movls.append(
                {"name": target, "target": list(self.points[target]), "pass": option == "PASS", "task": self.task}
                | {"override": self.override, "from": list(self.pos), "busy": len(self.queue)}
            )
            return
        super().movl(target, option)


KEPT = "длительность не измерена, «от маршрута» оставлено — рука не прошла"


@pytest.mark.parametrize(
    "skip, labels, said",
    [
        (  # нижняя точка P1: рука до неё не дошла
            (("GL_X9_3", None),),
            ["A P1 10%", "A P1 30%"],
            "не измерено — рука не прошла вершину 2 (420, -200, -70).",
        ),
        ((("GL_X9_4", "PASS"),), ["B 30%"], f"{KEPT} вершину 2 (350, 40, -20)."),  # цепочка проскочила P2
        (
            (("GL_X9_2", "PASS"), ("GL_X9_6", "PASS")),
            ["B 30%"],
            f"{KEPT} вершины 1 (420, -200, -20), 3 (280, -220, -20).",
        ),
    ],
    ids=["A", "B", "B-two"],
)
def test_route_with_an_unreached_vertex(make, tmp_path, monkeypatch, skip, labels, said):  # п.4
    fake = make(cls=SkipMove)
    fake.skip = skip
    fake.start()
    _, done, out, data = drive(fake, tmp_path, monkeypatch)
    assert not done and data["completed"] is False and data["not_measured"] == labels
    for row in [*data["results"]["A"], data["results"]["B"]]:
        bad = row["label"] in labels
        assert (row["duration_s"] is None, row["missed"] is not None) == (bad, bad), row
        if bad and row["label"].startswith("B"):
            assert row["deviation_mm"] > 20, row  # для B отклонение и есть искомое: оно остаётся
            assert re.search(r"\| B 30% \| не измерено \| [0-9]", out), out
        else:
            assert (row["deviation_mm"] is None) == bad, row
    assert f"{labels[0]}: {said}" in out and "ПРОГОН НЕ ЗАСЧИТАН" in out
    assert "ПРОГОН ПРЕРВАН" not in out and fake.regs[RETURN] == 1  # прогон дошёл, STOP не писался
    assert (STOP, 1) not in fake.link.writes


class OnlySettleStops(Fake):
    """MotionStop из f2 не действует: остановить руку может только сама f1."""

    def motion_stop(self) -> None:
        if self.task != "f2":
            super().motion_stop()


def test_stop_during_settle_stops_the_arm(make):  # п.7: MotionStop в settle
    fake = make(cls=OnlySettleStops)
    fake.tail = 40.0  # MovL возвращается за 40 мм до цели: рука ещё едет, f1 уже в settle
    fake.start()
    go(fake)
    send(fake, 1, 1)
    fake.until(lambda: len(fake.movls) == 1 and math.dist(fake.pos[:3], W) < 35)
    fake.link.write(STOP, 1)
    fake.advance(2.0)
    assert math.dist(fake.pos[:3], W) > 10 and fake.regs[STOPPED] == 1


class ThirdMovLRaises(Fake):
    def movl(self, target, option=None) -> None:
        if len(self.movls) == 2:
            raise RuntimeError("MovL boom")
        super().movl(target, option)


def test_move_error_stops_the_arm(make):  # п.7: MotionStop после ошибки хода
    fake = make(cls=ThirdMovLRaises).start()
    go(fake)
    command(fake, 1, 1)
    command(fake, 3, 2)  # цепочка: второй отрезок бросает, пока рука идёт в P1
    assert fake.regs[CODE] == 2 and fake.motion_stops
    assert math.dist(fake.pos[:3], P1) > 50


def test_watchdog_writes_stop_itself(make):  # п.7: запись STOP в Recorder
    fake = make()
    fake.link.bias[2] = -61.0
    with pytest.raises(extra_read.ReaderError, match="сторож"):
        x9_read.Recorder(fake.link, fake.clock)()
    assert fake.link.writes == [(STOP, 1)]
    quiet = make()
    quiet.link.bias[2] = -61.0
    recorder = x9_read.Recorder(quiet.link, quiet.clock)
    recorder.armed = False
    assert recorder().z < -80 and quiet.link.writes == []


class Stub:
    """Крошечный Modbus TCP на свободном порту 127.0.0.1.

    «silent» молчит, «answer» отвечает. ``drop()`` сбрасывает соединения (RST), как при обрыве связи.
    """

    def __init__(self, mode: str) -> None:
        self.mode, self.requests = mode, 0
        self.clients: list[socket.socket] = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        ALLOWED_PORTS.add(self.port)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                client = self.server.accept()[0]
                self.clients.append(client)
                threading.Thread(target=self._talk, args=(client,), daemon=True).start()

    def _talk(self, client: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while request := client.recv(260):
                self.requests += 1
                if self.mode == "silent":
                    continue
                if request[7] == 3:  # чтение: нули
                    count = int.from_bytes(request[10:12], "big")
                    body = bytes((request[6], 3, 2 * count)) + bytes(2 * count)
                else:  # запись одного регистра: эхо
                    body = request[6:12]
                client.sendall(request[:2] + bytes(2) + len(body).to_bytes(2, "big") + body)

    def drop(self) -> None:
        """Звать только когда ответ уже прочитан: RST выбрасывает непрочитанное у клиента."""
        linger = struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0)  # linger 0: close шлёт RST
        while self.clients:
            client = self.clients.pop()
            client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            client.close()

    def close(self) -> None:
        for item in (self.server, *self.clients):
            item.close()


@pytest.fixture
def stub():
    made: list[Stub] = []

    def build(mode: str) -> Stub:
        made.append(Stub(mode))
        return made[-1]

    yield build
    for item in made:
        item.close()


def test_link_does_not_hang_on_a_silent_server(stub):  # п.8
    server = stub("silent")
    link = x9_read.Link(server.port)
    seen: list[BaseException] = []

    def call() -> None:
        try:
            link.read(0x1600, 2)
        except BaseException as exc:  # noqa: BLE001 - причину отдаём тесту
            seen.append(exc)

    worker = threading.Thread(target=call, daemon=True)  # зависшее чтение не вешает прогон
    started = time.perf_counter()
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert time.perf_counter() - started < 1.2  # по умолчанию pymodbus висел бы ≈ 8 с
    assert [type(exc) for exc in seen] == [extra_read.ReaderError]
    assert server.requests == 1  # без повторов
    link.close()


@pytest.mark.parametrize("first", ["read", "write"])
def test_link_reconnects_after_a_dropped_connection(stub, first):  # п.8
    server = stub("answer")
    link = x9_read.Link(server.port)
    assert link.read(0x1600, 2) == [0, 0]
    server.drop()  # обрыв МЕЖДУ запросами: только такой pymodbus сам не переживает
    time.sleep(0.1)  # RST дошёл
    with pytest.raises(extra_read.ReaderError):
        link.read(0x1600, 2) if first == "read" else link.write(STOP, 1)
    link.write(STOP, 1)  # следующий обмен идёт по новому соединению
    assert link.read(0x1600, 2) == [0, 0]
    link.close()


class Tight(Fake):
    """Предел J4 сужен на время одной команды; поза уплывает на 0.9° RZ (в пределах допуска at())."""

    kind = 0
    drift_at_override = 0

    def write_register(self, addr, typ, value) -> None:
        super().write_register(addr, typ, value)
        if int(addr) == STEP and value == 40 + self.kind:
            self.lua.execute("J4_LIM = 91.2")  # из потока робота

    def set_override(self, value) -> None:
        super().set_override(value)
        if len(self.overrides) == self.drift_at_override:
            self.pos[3] -= 0.9


GLOBAL_LIMITS = edit(CONFIRMED, "local J1_LIM, J2_LIM, J4_LIM = 120", "J1_LIM, J2_LIM, J4_LIM = 120")


@pytest.mark.parametrize("kind, args", [(2, {"arg": 1, "spd": 10}), (3, {}), (4, {}), (5, {}), (6, {"spd": 10})])
@pytest.mark.parametrize("drift", [False, True])
def test_first_segment_is_checked_from_the_actual_pose(make, kind, args, drift):  # п.10
    fake = make(cls=Tight)
    fake.kind = kind
    fake.start(GLOBAL_LIMITS)
    go(fake)
    command(fake, 1, 1)  # в W: J4 = −90.76, до суженного предела 91.2 остаётся 0.44°
    if drift and kind == 4:
        fake.drift_at_override = 3  # после хода в C0, прямо перед первым смещённым ходом
    elif drift:
        fake.pos[3] -= 0.9
    command(fake, kind, 2, **args)
    offsets = [m for m in fake.movls if m["name"] == "offset"]
    if drift:
        assert fake.regs[CODE] == 8
        assert offsets == [] and len(fake.movls) == (2 if kind == 4 else 1)
    elif kind == 4:
        assert len(offsets) == 1  # дальше суженный предел не пускает уже сам номинал
    else:
        assert fake.regs[CODE] == 1 and len(fake.movls) > 1
