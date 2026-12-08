"""Тесты пробы f1 на подделках: программа робота — в lupa, читатель — против своего сервера.

Purpose: проверить f1_sysreg.lua и f1_read.py без Virtual Robot и без робота.

Сетевой запрет ставится ДО импорта проверяемого кода: соединение разрешено только с сервером,
который поднял сам тест, на 127.0.0.1; порты 502 и 504 запрещены всегда. Урок:
docs/claude/memory/feedback_a_renamed_patch_target_sends_a_test_to_the_live_robot.md.

Запуск из корня репозитория::

    GATE="$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh"
    PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 bash "$GATE" light <сессия> \
        uv run --no-project --with pytest --with lupa python -m pytest \
        -p no:cacheprovider robot/pc_platform_probe/fable/test_f1.py -q
"""

from __future__ import annotations

import os
import re
import socket
import socketserver
import struct
import sys
import threading
from pathlib import Path

import pytest

__all__: list[str] = []

HERE = Path(__file__).resolve().parent
ALLOWED_PORTS: set[int] = set()
VIOLATIONS: list[str] = []
OWN_TESTS = Path(__file__).name + "::"
NET_EVENTS = frozenset({"socket.connect", "socket.sendto", "socket.sendmsg"})
SPAWN_EVENTS = frozenset(
    {"subprocess.Popen", "_winapi.CreateProcess", "os.system", "os.exec", "os.spawn", "os.startfile"}
)


class NetworkForbidden(AssertionError):
    """Тест пошёл туда, куда ему нельзя. Не OSError: её клиент не проглотит как «нет связи»."""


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
    """Хук аудита: срабатывает до системного вызова, во всех потоках; исключение отменяет вызов."""
    if event in NET_EVENTS:
        address = args[1]
        if _own_server(address) or (event == "socket.sendmsg" and address is None):
            return
        what = f"{event} {address!r}"
    elif event in SPAWN_EVENTS:
        what = f"{event}: тесты f1 не запускают дочерние процессы"
    else:
        return
    if not _armed():
        return
    VIOLATIONS.append(what)
    raise NetworkForbidden(what)


sys.addaudithook(network_hook)

sys.path.insert(0, str(HERE))
import f1_read  # noqa: E402
import lupa  # noqa: E402  (жёсткий импорт: без lupa тесты Lua не должны тихо пропасть)

IMPORT_VIOLATIONS = list(VIOLATIONS)
LUA_SOURCE = (HERE / "f1_sysreg.lua").read_text(encoding="utf-8")
READER_SOURCE = (HERE / "f1_read.py").read_text(encoding="utf-8")
BASE = 0x1780


@pytest.fixture(autouse=True)
def no_violations():
    VIOLATIONS.clear()
    yield
    seen = list(VIOLATIONS)
    VIOLATIONS.clear()
    ALLOWED_PORTS.clear()
    assert seen == [], f"тест пытался выйти за белый список: {seen}"


# ── подделка платформы робота ──────────────────────────────────────────────────────────────────

SHIM = """
function ReadModbus(addr, kind)
  local v = py_read(addr, kind)
  if v == nil then error("ReadModbus: address not available") end
  return v
end
function MultiReadModbus(addr, n, kind)
  local t = py_mread(addr, n, kind)
  if t == nil then error("MultiReadModbus: address not available") end
  return t
end
function WriteModbus(addr, kind, v)
  if not py_write(addr, kind, v) then error("The value range is -32768~32767") end
end
function RobotX() return py_getter("x") end
function RobotY() return py_getter("y") end
function RobotZ() return py_getter("z") end
function RobotRZ() return py_getter("rz") end
function RobotHand() return py_getter("hand") end
function TimerOn() py_timer_on() end
function TimerRead() return py_timer_read() end
function SetGlobalPoint(id, name, x, y, z, rz, hand)
  if not py_set_point(id, name, x, y, z, rz, hand) then error("Input wrong hand parameter!") end
end
function ReadPoint(name, key)
  local v = py_read_point(name, key)
  if v == nil then error("no such point") end
  return v
end
function print(...) py_say(...) end
local real_pcall = pcall
function pcall(f, ...)
  -- тревога контроллера: ошибка мимо pcall программы, дальше она не идёт
  if f == SetGlobalPoint and py_halt() then error("controller alarm", 0) end
  return real_pcall(f, ...)
end
for _, name in ipairs({"MovL", "MovP", "MovJ", "MovLR", "MArchL", "MArchP", "RobotServoOn",
                       "RobotServoOff", "MotionStop", "DO", "WritePoint", "ConnectMBC", "DELAY"}) do
  _G[name] = function() py_forbidden(name) end
end
"""


def _dw_words(value_milli: int) -> tuple[int, int]:
    raw = value_milli & 0xFFFFFFFF
    return raw & 0xFFFF, raw >> 16


def _signed(word: int) -> int:
    return word - 65536 if word >= 32768 else word


class FakeRobot:
    """Регистры, поза, часы. Поведение взято из отчётов проб VRC (знаковые слова, DW младшим словом)."""

    def __init__(self, pose=(437.003, -266.902, 0.0, 0.0), joints=(-62.827, 62.824, 0.0, 0.002)):
        self.pose = dict(zip(("x", "y", "z", "rz"), pose))
        self.getter_pose = dict(self.pose)
        self.joints = joints
        self.hand = 0
        self.sys_readable = True
        self.getters_ok = True
        self.short_block = False
        self.reject_all_points = False
        self.silent_points: set[int] = set()  # id точек: вызов проходит, но ничего не записано
        self.mangle_z = False  # точка записана, но Z в ней не тот
        self.sys_zero = False  # системная область читается и вся нулевая
        self.halt_on_set_point = False  # тревога контроллера: программа встаёт, pcall её не ловит
        self.declared: set[str] = set()  # точки, объявленные в текущем прогоне
        self.point_reads: list[str] = []
        self.undeclared_reads: list[str] = []
        self.mread_us = 25  # цена одного MultiReadModbus
        self._mread_cache: dict[tuple, object] = {}
        self.user: dict[int, int] = {}
        self.writes: list[int] = []
        self.forbidden: list[str] = []
        self.points: dict[str, dict] = {}
        self.said: list[str] = []
        self.clock_us = 5_000_000
        self.timer_on = False
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)

    def _sys_word(self, addr: int) -> int:
        words: dict[int, int] = {}
        for i, key in enumerate(("x", "y", "z")):
            lo, hi = _dw_words(round(self.pose[key] * 1000))
            words[0x00F0 + 2 * i], words[0x00F1 + 2 * i] = lo, hi
        lo, hi = _dw_words(round(self.pose["rz"] * 1000))
        words[0x00FA], words[0x00FB] = lo, hi
        for i, joint in enumerate(self.joints):
            lo, hi = _dw_words(round(joint * 1000))
            words[0x0168 + 2 * i], words[0x0169 + 2 * i] = lo, hi
        return _signed(words.get(addr, 0))

    def _word(self, addr: int):
        if addr < 0x1000:
            if self.sys_zero:
                return 0
            return self._sys_word(addr) if self.sys_readable else None
        return self.user.get(addr, 0)

    def read(self, addr, kind):
        self.clock_us += 25
        if kind == "DW":
            lo, hi = self._word(addr), self._word(addr + 1)
            if lo is None or hi is None:
                return None
            value = (hi % 65536) * 65536 + (lo % 65536)
            return value - 2**32 if value >= 2**31 else value
        return self._word(addr)

    def mread(self, addr, n, kind):
        self.clock_us += self.mread_us
        if not self.sys_readable and addr < 0x1000:
            return None
        count = 3 if self.short_block else n
        # кэш только ради скорости: серия Q3 зовёт этот метод 50 000 раз
        key = (addr, count, self.sys_zero, tuple(self.pose.values()), tuple(self.joints))
        if key not in self._mread_cache:
            self._mread_cache[key] = self.lua.table_from([self._word(addr + i) for i in range(count)])
        return self._mread_cache[key]

    def write(self, addr, kind, value):
        if kind != "W" or not -32768 <= value <= 32767 or value != int(value):
            return False
        self.writes.append(addr)
        self.user[addr] = int(value)
        return True

    def getter(self, key):
        self.clock_us += 8000
        if not self.getters_ok:
            return None
        return self.hand if key == "hand" else self.getter_pose[key]

    def do_timer_on(self):
        self.timer_on = True

    def timer_read(self):
        if not self.timer_on:
            return 0
        now = self.clock_us // 1000
        self.clock_us += 16000
        return now

    def set_point(self, point_id, name, x, y, z, rz, hand):
        if self.reject_all_points or hand not in (0, 1):
            return False
        self.declared.add(name)
        if point_id not in self.silent_points:
            stored_z = z + 5 if self.mangle_z else z
            self.points[name] = {"id": point_id, "X": x, "Y": y, "Z": stored_z, "RZ": rz, "hand": hand}
        return True

    def read_point(self, name, key):
        self.point_reads.append(name)
        if name not in self.declared:
            self.undeclared_reads.append(name)
        point = self.points.get(name)
        return None if point is None else point[key]

    def run(self) -> dict[int, int]:
        g = self.lua.globals()
        g.py_read, g.py_mread, g.py_write, g.py_getter = self.read, self.mread, self.write, self.getter
        g.py_timer_on, g.py_timer_read = self.do_timer_on, self.timer_read
        g.py_set_point, g.py_read_point = self.set_point, self.read_point
        g.py_say = lambda *parts: self.said.append(" ".join(str(p) for p in parts))
        g.py_forbidden = self.forbidden.append
        g.py_halt = lambda: self.halt_on_set_point
        self.declared = set()
        self.lua.execute(SHIM)
        try:
            self.lua.execute(LUA_SOURCE)
        except lupa.LuaError:
            if not self.halt_on_set_point:
                raise
        return {off: self.user.get(BASE + off, 0) for off in range(64)}


def block(regs: dict[int, int], start: int, count: int) -> list[int]:
    return [regs[start + i] for i in range(count)]


Q4_LIMIT = "Проверены только вызов и координаты X, Y, Z, RZ: рука точки обратно не читается."


def verdict_lines(regs: dict[int, int]) -> list[str]:
    return f1_read.verdicts(f1_read.decode([regs[i] & 0xFFFF for i in range(64)]))


def q_lines(regs: dict[int, int], question: str) -> list[str]:
    return [line for line in verdict_lines(regs) if line.startswith(question + ":")]


def stretched() -> FakeRobot:
    robot = FakeRobot(pose=(600.0, 0.0, 0.0, 0.0), joints=(0.0, 0.0, 0.0, 0.0))
    robot.hand = -1
    return robot


def _not_accepted(x0: int, x1: int) -> str:
    return (
        "Q4: RobotHand=-1; точка с рукой 0 — НЕ принята: вызов прошёл, но обратное чтение не равно "
        f"записанному X={x0}, точка с рукой 1 — НЕ принята: вызов прошёл, но обратное чтение не равно "
        f"записанному X={x1}. " + Q4_LIMIT
    )


# ── программа робота ───────────────────────────────────────────────────────────────────────────


def test_network_guard_was_on_during_import():
    assert IMPORT_VIOLATIONS == []


def test_all_readable_gives_full_answer():
    regs = FakeRobot().run()
    assert block(regs, 0, 4) == [241, 3, 99, 7]
    assert block(regs, 4, 4) == [4370, -2669, 0, 0]  # системные, x0.1
    assert block(regs, 8, 4) == [4370, -2669, 0, 0]  # геттеры, x0.1
    assert block(regs, 12, 4) == [0, 0, 0, 0]
    assert block(regs, 16, 5) == [1, -628, 628, 0, 0]
    assert 0 <= regs[21] <= 50  # прямая задача сходится до 0,05 мм
    assert block(regs, 22, 4) == [50, 1266, 100, 3216]  # длина серии регистров - в тысячах
    assert block(regs, 26, 6) == [0, 1, 1, 3, 270, 1]
    assert block(regs, 32, 3) == [1, 401, 401]


def test_negative_and_fractional_values_keep_sign_and_rounding():
    robot = FakeRobot(pose=(-100.0, 350.0, -50.5, 90.25))
    regs = robot.run()
    assert block(regs, 4, 4) == [-1000, 3500, -505, 903]
    assert block(regs, 12, 4) == [0, 0, 0, 0]


def test_mismatch_between_registers_and_getters_is_reported():
    robot = FakeRobot()
    robot.pose["x"] = 438.237  # системный регистр врёт на 1,234 мм
    regs = robot.run()
    assert block(regs, 12, 4) == [1234, 0, 0, 0]
    assert regs[1] == 3


def test_wrong_joint_registers_show_a_large_fk_error():
    regs = FakeRobot(joints=(0.0, 0.0, 0.0, 0.0)).run()  # прямая задача даёт X = 600, Y = 0
    assert regs[21] == 32767


def test_system_area_unreadable_from_lua_does_not_stop_the_probe():
    robot = FakeRobot()
    robot.sys_readable = False
    regs = robot.run()
    assert block(regs, 0, 4) == [241, 3, 99, 0]
    assert block(regs, 4, 4) == [0, 0, 0, 0]
    assert block(regs, 8, 4) == [4370, -2669, 0, 0]
    assert block(regs, 16, 6) == [0, 0, 0, 0, 0, 0]
    assert block(regs, 22, 4) == [0, 0, 100, 3216]


def test_short_block_counts_as_unreadable_block_but_single_reads_work():
    robot = FakeRobot()
    robot.short_block = True
    regs = robot.run()
    assert regs[3] == 6
    assert block(regs, 4, 4) == [0, 0, 0, 0]
    assert block(regs, 22, 2) == [0, 0]


def test_getters_without_pose_do_not_stop_the_probe():
    robot = FakeRobot()
    robot.getters_ok = False
    regs = robot.run()
    assert block(regs, 0, 4) == [241, 3, 99, 7]
    assert block(regs, 8, 4) == [0, 0, 0, 0]
    assert block(regs, 12, 4) == [0, 0, 0, 0]
    assert block(regs, 24, 3) == [0, 0, -2]  # серии геттеров нет, рука не прочитана
    assert regs[31] == 0


def test_extended_arm_with_fixed_hand_is_accepted_by_this_model():
    robot = FakeRobot(pose=(600.0, 0.0, 0.0, 0.0), joints=(0.0, 0.0, 0.0, 0.0))
    robot.hand = -1
    regs = robot.run()
    assert block(regs, 26, 4) == [-1, 1, 1, 3]
    assert q_lines(regs, "Q4") == [
        "Q4: RobotHand=-1; точка с рукой 0 — принята (обратное чтение X=421 совпало), "
        "точка с рукой 1 — принята (обратное чтение X=421 совпало). " + Q4_LIMIT
    ]
    assert robot.points["GL_F1A"] == {"id": 88, "X": 421, "Y": 0, "Z": -20, "RZ": 0, "hand": 0}
    assert robot.points["GL_F1B"]["hand"] == 1


def test_controller_rejecting_every_point_is_reported_not_fatal():
    robot = FakeRobot(pose=(600.0, 0.0, 0.0, 0.0), joints=(0.0, 0.0, 0.0, 0.0))
    robot.hand = -1
    robot.reject_all_points = True
    regs = robot.run()
    assert block(regs, 26, 4) == [-1, 0, 0, 0]
    assert regs[1] == 3
    assert any("отказ" in line for line in robot.said)


def test_probe_commands_no_motion_and_writes_only_its_block():
    robot = FakeRobot()
    robot.run()
    assert robot.forbidden == []
    assert robot.writes != []
    assert all(BASE <= addr <= BASE + 63 for addr in robot.writes)
    assert set(robot.points) == {"GL_F1A", "GL_F1B"}
    assert robot.said[0] == "f1: start" and robot.said[-1] == "f1: конец"


def test_source_has_no_motion_servo_or_output_call():
    calls = re.findall(
        r"\b(MovL|MovP|MovJ|MovLR|MArchL|MArchP|RobotServoOn|RobotServoOff|MotionStop|DO|WritePoint"
        r"|ContinueCartesianJOG|PAUSE|QUIT|MultiTask|AuxTasks|DELAY)\s*\(",
        LUA_SOURCE,
    )
    assert calls == []


# ── ложное «да» ─────────────────────────────────────────────────────────────────────────────


def test_q4_silent_non_write_is_not_accepted():
    robot = stretched()
    robot.silent_points = {88, 89}
    regs = robot.run()
    assert q_lines(regs, "Q4") == [_not_accepted(421, 421)]
    assert sum("обратное чтение совпало: false" in line for line in robot.said) == 2


def test_q4_second_run_stale_point_is_not_accepted():
    robot = stretched()
    robot.run()
    assert (robot.points["GL_F1A"]["X"], robot.points["GL_F1B"]["X"]) == (421, 421)  # есть чему залежаться
    robot.silent_points = {88, 89}
    regs = robot.run()
    assert q_lines(regs, "Q4") == [_not_accepted(422, 422)]


def test_q4_second_run_writes_a_different_x_and_is_accepted():
    robot = stretched()
    robot.run()
    regs = robot.run()
    assert (robot.points["GL_F1A"]["X"], robot.points["GL_F1B"]["X"]) == (422, 422)
    assert regs[29] == 3
    regs = robot.run()
    assert (robot.points["GL_F1A"]["X"], regs[29]) == (423, 3)


def test_q4_stretched_x_never_equals_a_bent_run_x():
    robot = FakeRobot()
    robot.run()
    assert robot.points["GL_F1A"]["X"] == 401  # согнутая рука: 400 + номер % 10
    robot.hand = -1
    robot.silent_points = {88, 89}
    robot.user[BASE + 32] = 0  # регистры обнулились, а точки остались
    assert robot.run()[29] == 0


def test_no_read_of_a_point_this_run_has_not_declared():
    robot = stretched()
    robot.run()  # первое объявление в памяти контроллера
    assert robot.point_reads != [] and robot.undeclared_reads == []
    robot.point_reads.clear()
    robot.reject_all_points = True
    regs = robot.run()
    assert (robot.point_reads, robot.undeclared_reads) == ([], [])
    assert block(regs, 27, 3) == [0, 0, 0]


def test_unfinished_run_prints_what_was_captured():
    robot = FakeRobot()
    robot.halt_on_set_point = True  # встала в Q4
    regs = robot.run()
    assert (regs[1], regs[2]) == (1, 70)
    lines = verdict_lines(regs)
    assert lines[1].startswith("Проба не дошла до конца: состояние 1, шаг 70.")
    assert "Q1: программа робота ЧИТАЕТ системные регистры позы блоком." in lines
    assert "Q2: в покое совпадают с геттерами по X, Y (наибольшая разница 0.000)." in lines
    assert any(line.startswith("Q3: поза из регистров 0.0253") for line in lines)
    assert any(line.startswith("Q5: нет функций:") for line in lines)
    assert "Q4: не отвечен: прогон не закончен." in lines
    early = dict(regs)
    early[2] = 20  # оборвалась до записи Q1: регистры дальше ещё не ответ
    lines = verdict_lines(early)
    assert "Q1: не снято, прогон оборвался раньше." in lines
    assert not any(line.startswith("Q2") for line in lines)
    early[2] = 10
    assert verdict_lines(early)[0] == "Прогон №1: поза не снята."


def test_q4_each_point_is_read_back_separately():
    for silent, mask in ((88, 2), (89, 1)):
        robot = stretched()
        robot.silent_points = {silent}
        assert robot.run()[29] == mask


def test_q4_readback_checks_every_written_coordinate():
    robot = stretched()
    robot.mangle_z = True
    assert robot.run()[29] == 0


def test_q4_not_stretched_arm_is_not_answered():
    robot = FakeRobot()
    regs = robot.run()
    assert q_lines(regs, "Q4") == [
        "Q4: этим прогоном НЕ отвечен: RobotHand=0, а нужна вытянутая рука (-1). "
        "Обратное чтение: точка 88 — совпало, точка 89 — совпало. " + Q4_LIMIT
    ]
    assert "f1: Q4 этим прогоном не отвечен: рука не вытянута (RobotHand не -1)" in robot.said


def test_q1_all_zero_system_block_is_not_read():
    robot = FakeRobot()
    robot.sys_zero = True
    regs = robot.run()
    assert q_lines(regs, "Q1") == ["Q1: программа робота НЕ читает системные регистры блоком: пришли одни нули."]
    assert q_lines(regs, "Q2") == []
    assert regs[3] == 8
    assert block(regs, 22, 2) == [0, 0]  # серию по нулевому блоку не снимаем


def test_saturated_difference_is_printed_as_bound():
    for wrong_x in (500.0, 300.0):  # разница с геттером в обе стороны
        robot = FakeRobot(joints=(0.0, 0.0, 0.0, 0.0))
        robot.pose["x"] = wrong_x
        lines = q_lines(robot.run(), "Q2")
        assert "Q2: НЕ совпадают с геттерами: наибольшая разница > 32.767 — адреса или формат другие." in lines
        assert "Q2: прямая задача по J1, J2 (плечи 300+300) расходится с X, Y на > 32.767 мм." in lines


def test_q2_stretched_arm_joint_check_is_not_answered():
    lines = q_lines(stretched().run(), "Q2")
    assert "Q2: проверка суставов не отвечена: рука не согнута, нужен прогон с согнутой рукой." in lines
    assert not any("прямая задача" in line for line in lines)
    bent = q_lines(FakeRobot().run(), "Q2")  # достижимость: на согнутой руке проверка есть
    assert any(line.startswith("Q2: прямая задача") for line in bent)


def test_q2_zero_z_and_rz_are_not_answered():
    assert q_lines(FakeRobot().run(), "Q2")[:2] == [
        "Q2: в покое совпадают с геттерами по X, Y (наибольшая разница 0.000).",
        "Q2: сравнение Z, RZ не отвечено: значение 0, сдвинь ось от нуля и повтори.",
    ]
    moved = q_lines(FakeRobot(pose=(437.003, -266.902, -50.5, 90.25)).run(), "Q2")
    assert moved[0] == "Q2: в покое совпадают с геттерами по X, Y, Z, RZ (наибольшая разница 0.000)."
    assert not any("значение 0" in line for line in moved)
    robot = FakeRobot()
    robot.pose["z"] = 5.0  # геттер 0, регистр не 0: это расхождение, а не «не отвечено»
    assert q_lines(robot.run(), "Q2")[0].startswith("Q2: НЕ совпадают с геттерами: наибольшая разница 5.000")


def test_q3_series_is_long_enough_and_resolution_is_honest():
    robot = FakeRobot()
    regs = robot.run()
    assert "f1: серия регистров: n=50000, всего 1266 мс" in robot.said
    assert q_lines(regs, "Q3") == [
        "Q3: поза из регистров 0.0253 ± 0.0003 мс за чтение (серия 50000), четыре геттера 32.2 ± 0.2 мс "
        "(шаг таймера 15.6 мс, один прогон)."
    ]
    started = robot.said.index("f1: серия началась: чтений регистров 50000")
    assert started < robot.said.index("f1: серия регистров: n=50000, всего 1266 мс")


def test_q3_slow_reads_shorten_the_series_and_the_reader_uses_the_real_count():
    robot = FakeRobot()
    robot.mread_us = 2000  # 100 пробных чтений дольше 100 мс
    regs = robot.run()
    assert "f1: серия началась: чтений регистров 1000" in robot.said
    assert "f1: серия регистров: n=1000, всего 2016 мс" in robot.said
    assert block(regs, 22, 2) == [1, 2016]
    assert q_lines(regs, "Q3")[0].startswith("Q3: поза из регистров 2.02 ± 0.02 мс за чтение (серия 1000), ")


def test_q3_saturated_series_and_one_tick_series_are_bounds():
    robot = FakeRobot()
    robot.mread_us = 700  # 35 с на серию
    regs = robot.run()
    assert regs[23] == 32767
    assert "f1: серия регистров: в регистре насыщение на 32767 мс" in robot.said
    assert "из регистров > 0.6553 (счётчик серии насыщен на 32767 мс)" in q_lines(regs, "Q3")[0]
    regs[23] = 16
    assert "из регистров < 0.0006 (серия не длиннее шага таймера)" in q_lines(regs, "Q3")[0]


def test_run_mark_differs_between_two_runs():
    robot = FakeRobot()
    first = verdict_lines(robot.run())
    assert first[0] == "Прогон №1: поза X=437.0 Y=-266.9 Z=0.0 RZ=0.0, RobotHand=0."
    robot.pose.update(x=600.0, y=0.0)
    robot.getter_pose.update(x=600.0, y=0.0)
    robot.hand = -1
    second = verdict_lines(robot.run())
    assert second[0] == "Прогон №2: поза X=600.0 Y=0.0 Z=0.0 RZ=0.0, RobotHand=-1."
    assert "f1: прогон №2: поза X=600.000 Y=0.000 Z=0.000 RZ=0.000, RobotHand=-1" in robot.said
    robot.user[BASE + 32] = 30000
    assert robot.run()[32] == 1


# ── читатель ───────────────────────────────────────────────────────────────────────────────────


class _Handler(socketserver.BaseRequestHandler):
    def _exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.request.recv(n - len(data))
            if not chunk:
                return b""
            data += chunk
        return data

    def handle(self):
        while True:
            head = self._exact(7)
            if not head:
                return
            tid, _pid, length, unit = struct.unpack(">HHHB", head)
            pdu = self._exact(length - 1)
            if not pdu:
                return
            fc = pdu[0]
            addr, count = struct.unpack(">HH", pdu[1:5]) if len(pdu) >= 5 else (0, 0)
            self.server.seen.append((unit, fc, addr, count))
            if fc != 3 or self.server.exception_code:
                body = bytes([fc | 0x80, self.server.exception_code or 1])
            else:
                words = [self.server.regs.get(addr + i, 0) & 0xFFFF for i in range(count)]
                body = bytes([3, 2 * count]) + struct.pack(f">{count}H", *words)
            self.request.sendall(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)


@pytest.fixture
def server():
    socketserver.ThreadingTCPServer.daemon_threads = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
    srv.regs, srv.seen, srv.exception_code = {}, [], 0
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    ALLOWED_PORTS.add(srv.server_address[1])
    yield srv
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=2)


def _load(server_obj, regs: dict[int, int]) -> None:
    server_obj.regs = {BASE + off: value for off, value in regs.items()}


def test_reader_gets_the_block_with_one_fc3_and_decodes_it(server):
    _load(server, FakeRobot().run())
    words = f1_read.read_block("127.0.0.1", server.server_address[1], 2, BASE, 64)
    assert server.seen == [(2, 3, 0x1780, 64)]
    result = f1_read.decode(words)
    assert result["probe_id"] == 241 and result["state"] == 3
    assert (result["sys_block_w"], result["sys_single_dw"], result["sys_single_w"]) == (True, True, True)
    assert result["sys_pose"] == [437.0, -266.9, 0.0, 0.0]
    assert result["getter_pose"] == [437.0, -266.9, 0.0, 0.0]
    assert result["joints"] == [-62.8, 62.8, 0.0, 0.0]
    assert (result["n_sys"], result["ms_sys"], result["n_get"], result["ms_get"]) == (50000, 1266, 100, 3216)
    assert (result["hand"], result["anchor_hand0"], result["anchor_hand1"]) == (0, True, True)
    assert result["api"]["MArchL"] is True and result["api"]["SocketServer"] is False


def test_reader_refuses_any_host_but_loopback_before_touching_the_network():
    with pytest.raises(f1_read.HostForbidden):
        f1_read.read_block("192.0.2.10", 502, 2, BASE, 64)
    assert VIOLATIONS == []  # до сокета дело не дошло: иначе сработал бы сетевой запрет
    assert f1_read.main(["--host", "192.0.2.10"]) == 2


def test_reader_reports_a_modbus_exception(server):
    server.exception_code = 2
    with pytest.raises(f1_read.ModbusError):
        f1_read.read_block("127.0.0.1", server.server_address[1], 2, BASE, 64)


def test_main_prints_answers_and_never_writes(server, capsys):
    _load(server, FakeRobot().run())
    assert f1_read.main(["--port", str(server.server_address[1])]) == 0
    out = capsys.readouterr().out
    assert "Q1: программа робота ЧИТАЕТ системные регистры" in out
    assert "Прогон №1: поза X=437.0 Y=-266.9 Z=0.0 RZ=0.0, RobotHand=0." in out
    assert "Q3: поза из регистров 0.0253 ± 0.0003 мс за чтение (серия 50000), четыре геттера 32.2 ± 0.2 мс" in out
    assert "Q4: этим прогоном НЕ отвечен: RobotHand=0" in out
    assert {fc for _unit, fc, _addr, _count in server.seen} == {3}


def test_verdicts_for_unreadable_registers_wrong_program_and_unfinished_run():
    robot = FakeRobot()
    robot.sys_readable = False
    regs = robot.run()
    words = [regs[i] & 0xFFFF for i in range(64)]
    lines = f1_read.verdicts(f1_read.decode(words))
    assert lines[1] == "Q1: программа робота НЕ читает системные регистры блоком."
    assert len(f1_read.verdicts(f1_read.decode([9] + words[1:]))) == 1
    unfinished = f1_read.verdicts(f1_read.decode([241, 1, 40] + words[3:]))
    assert unfinished[0].startswith("Прогон №1:") and "не дошла до конца" in unfinished[1]


def test_reader_module_has_one_function_code_and_it_is_read():
    assert set(re.findall(r"\bFC_[A-Z_]+\b", READER_SOURCE)) == {"FC_READ_HOLDING"}
    assert f1_read.FC_READ_HOLDING == 3
    assert "sendto" not in READER_SOURCE


def test_network_guard_blocks_the_live_simulator_port():
    # Сокет не создаётся: событие аудита подаётся вручную, его получает установленный хук.
    with pytest.raises(NetworkForbidden):
        sys.audit("socket.connect", None, ("127.0.0.1", 504))
    with pytest.raises(NetworkForbidden):
        sys.audit("socket.connect", None, ("192.0.2.10", 502))
    assert VIOLATIONS == ["socket.connect ('127.0.0.1', 504)", "socket.connect ('192.0.2.10', 502)"]
    VIOLATIONS.clear()  # нарушения были намеренными
    assert socket.AF_INET  # модуль нужен серверу тестов; здесь соединений нет
