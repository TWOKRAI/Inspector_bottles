"""x9 «большие движения»: клиент для ``x9_cycle.lua``.

ЕСТЬ ДВИЖЕНИЕ. Только Virtual Robot на ``127.0.0.1:504`` (unit 2). Другой адрес — отказ.

Порядок: в DRAStudio активны UF 0 и TF 0; вставить ``x9_cycle.lua`` в ``main.lua``, нажать Run, затем::

    python x9_read.py run     # сверит регистры с моделью, спросит yes; один отчёт на прогон
    python x9_read.py stop    # STOP из другого окна; быстрее — кнопка Stop в DRAStudio

Позу клиент только читает из системных регистров порта 504 (DW, младшее слово первым, 0.001):
один FC3 с ``0x00F0`` на 12 слов (X ``0x00F0``, Y ``0x00F2``, Z ``0x00F4``, RZ ``0x00FA``) и второй с
``0x0168`` на 8 слов (J1..J4). Чтение идёт непрерывно от GO до конца программы.

Отчёт: ``extra/reports/<дата>_<время>_x9/`` (``report.md``, ``report.json``, ``samples.csv``).
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import math
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from pymodbus.client import ModbusTcpClient

from extra_read import BASE, GO, HOST, PORT, STATE, UNIT, ModbusLink, ReaderError
from motion_read import RETURNS, STATES, STEP, STOPS, Block, _ready, cmd_stop
from x8_read import _i32, _s16, read_all

PROBE = 9
REPORTS = Path(__file__).resolve().parent / "reports"

# --- модель: те же числа, что в x9_cycle.lua ---
ZONE = ((250.0, 450.0), (-250.0, 100.0), (-80.0, -10.0))  # X, Y, Z
ARM_MM = 300.0
Z_UP, Z_DOWN, Z_BASE = -20.0, -70.0, -45.0
W_XY, BIN_XY = (300.0, -100.0), (260.0, 80.0)
PI_XY = ((420.0, -200.0), (350.0, 40.0), (280.0, -220.0))
OFFSETS = ((30, 0, 0, 0), (0, 30, 0, 0), (0, 0, -30, 0), (0, 0, 0, 20), (20, -20, -20, -15))
SPEEDS = (10, 30)
E_REPEATS = 3

# --- регистры программы ---
HB_F1, HB_F2 = 0x1603, 0x1613
R_REASON, R_STOPPED, R_RETURN, R_START, R_TARGET = 0x1608, 0x1609, 0x160A, 0x160C, 0x1611
C_HALT, C_KIND, C_SEQ, C_ARG, C_SPD = 0x1623, 0x1624, 0x1625, 0x1626, 0x1627
DONE, CODE = 0x1638, 0x1639
R_HALT, R_OFF = 0x1650, 0x1660
CMD_TO_W, CMD_CYCLE, CMD_CHAIN, CMD_OFFSETS, CMD_RETARGET, CMD_STOP_MEASURE, CMD_END = 1, 2, 3, 4, 5, 6, 9
# --- системные регистры контроллера: ТОЛЬКО чтение ---
SYS_POSE, SYS_POSE_COUNT = 0x00F0, 12
SYS_JOINTS, SYS_JOINTS_COUNT = 0x0168, 8
SYS_SCALE = 0.001

WATCH_MM = 3.0  # сторож зоны
MODEL_TOL = 0.5  # мм и градусы: регистры против модели до «yes»
STILL_EPS = 0.05  # мм и градусы: меньше — поза не менялась (на VRC в покое расхождения до 0.036)
STILL_S = 0.2
HOME_TOL = 0.1  # конец прогона, по каждой оси: регистры против регистров до GO
DEVIATE_MM = 3.0  # D: рука ушла с прямой W -> P1
POLL_S = 0.005
STALL_S, COMMAND_TIMEOUT_S, END_WAIT_S = 10.0, 90.0, 10.0
HB2_STALL_S = 1.0  # f2 в ходе тикает не реже ≈ 13 раз в секунду (x8): секунда молчания — задача не работает
LINK_TIMEOUT_S = 0.5  # на петле ответ ≈ 0.2 мс
VERTEX_TOL = 6.0  # мм: регистры раз в ≈ 30 мс, на 30 % это до 4.5 мм пути
PASS_OVERLAP = 5.0  # мм: цепочка B срезает углы (SetOverlapDistance(5))
EXPECTED_TIME = "2–4 минуты (расчёт по длинам и скоростям, на VRC не мерялась)"
NOT_MEASURED = "не измерено"
SERVO_WARNING = "Серво может быть ещё включено: проверьте DRAStudio и нажмите там Stop."

REASONS = {
    1: "поза не читается",
    3: "точка не объявилась или ReadPoint разошёлся",
    4: "на платформе нет нужной функции (или math считает не так)",
    5: "скорость не задалась",
    6: "поза на GO отличается от позы на старте программы",
    8: "STOP выставлен до GO",
    12: "задача f2 упала с ошибкой",
    14: "серво не включилось",
    15: "RobotHand не 0 и не 1",
    20: "стартовая поза вне зоны X 250…450, Y −250…100, Z −80…−10",
    21: "|RZ| стартовой позы больше 150°",
    22: "цель или отрезок маршрута вне зоны",
    23: "цель или отрезок за пределом сустава (J1, J2, J4)",
    24: "пределы осей не подтверждены (LIMITS_CONFIRMED = false): движения нет",
}
CODES = {
    2: "ошибка вызова на роботе",
    3: "STOP",
    4: "поза не успокоилась",
    5: "рука не там, где должна быть",
    6: "MotionStop не остановил: стоп увиден далеко от цели, а рука дошла",
    7: "рука не поехала (серво выключено?)",
    8: "отрезок от фактической позы вне зоны или за пределом сустава",
}
NOTES = (
    "Разрешение: системные регистры в ходе обновляются ≈ 31–33 раза в секунду (≈ 30 мс); времена и пути "
    "точнее этого не бывают.",
    "Длительность A и B — от первого изменения позы до начала финальной неподвижной серии (≥ 200 мс).",
    "E — от записи «стопа замера» до начала неподвижной серии после неё; D — от той же записи до первого "
    "отсчёта дальше 3 мм от прямой W → P1. Доставка команды роботу входит в оба числа.",
    "D: большая часть времени — ожидание покоя в самой пробе перед новым ходом (10 одинаковых чтений позы), "
    "это не задержка контроллера.",
    f"Вершина маршрута A и B считается пройденной, если отсчёт подошёл ближе {VERTEX_TOL:g} мм "
    f"(B: +{PASS_OVERLAP:g} мм на срез угла); иначе длительность части — «не измерено», у A — и «от маршрута»; "
    "у B «от маршрута» остаётся: срез угла PASS на VRC неизвестен.",
    "Сторож на ПК (зона + 3 мм) НЕ защищает от предела оси: задержка стопа ≈ 0,15–0,2 с.",
    "ЧИСЛА С VRC — про симулятор, не про железо.",
)


def check_host(host: str) -> None:
    if host != HOST:
        raise ReaderError(f"адрес {host!r} запрещён: x9 работает только с {HOST} (Virtual Robot). Ничего не отправлено")


# =====================  МОДЕЛЬ РУКИ  ==========================================
class Sample(NamedTuple):
    t: float
    part: int
    x: float
    y: float
    z: float
    rz: float
    j1: float
    j2: float
    j3: float
    j4: float


def read_arm(link: Any) -> tuple[float, ...]:
    """(X, Y, Z, RZ, J1, J2, J3, J4) из системных регистров."""
    pose = link.read(SYS_POSE, SYS_POSE_COUNT)
    joints = link.read(SYS_JOINTS, SYS_JOINTS_COUNT)

    def value(words: list[int], at: int) -> float:
        return round(_i32(words[at], words[at + 1]) * SYS_SCALE, 3)

    return (*(value(pose, at) for at in (0, 2, 4, 10)), *(value(joints, at) for at in (0, 2, 4, 6)))


def ik(x: float, y: float) -> list[tuple[float, float]]:
    """Обе локтевые конфигурации (J1, J2) для плеч 300 + 300, ноль J1 по +X."""
    cos2 = (x * x + y * y - 2 * ARM_MM**2) / (2 * ARM_MM**2)
    if not -1 <= cos2 <= 1:
        return []
    heading = math.degrees(math.atan2(y, x))
    bend = math.degrees(math.acos(cos2))
    return [(heading - sign * bend / 2, sign * bend) for sign in (1, -1)]


def model_mismatch(arm: tuple[float, ...], program: list[float]) -> list[str]:
    """Что в регистрах не сходится с моделью и с позой программы. Пусто — сходится."""
    x, y, z, rz, j1, j2, j3, j4 = arm
    bad: list[str] = []
    closest = min((max(abs(j1 - a), abs(j2 - b)) for a, b in ik(x, y)), default=math.inf)
    if closest > MODEL_TOL:
        bad.append(f"J1 {j1}, J2 {j2} не сходятся с обратной задачей по X {x}, Y {y}")
    if abs(j3 - z) > MODEL_TOL:
        bad.append(f"J3 {j3} не равен Z {z}")
    if abs(j4 - (rz - j1 - j2)) > MODEL_TOL:
        bad.append(f"J4 {j4} не равен RZ − J1 − J2 = {rz - j1 - j2:.3f}")
    for name, register, own in zip(("X", "Y", "Z", "RZ"), (x, y, z, rz), program):
        if abs(register - own) > MODEL_TOL:
            bad.append(f"регистр {name} {register} расходится с позой программы {own}")
    return bad


def outside(sample: Sample) -> str | None:
    for name, value, (low, high) in zip("XYZ", (sample.x, sample.y, sample.z), ZONE):
        if value < low - WATCH_MM or value > high + WATCH_MM:
            return f"{name} = {value}"
    return None


# =====================  ЧИСЛА ПО ОТСЧЁТАМ  ====================================
def _differs(a: Sample, b: Sample) -> bool:
    return max(abs(a.x - b.x), abs(a.y - b.y), abs(a.z - b.z), abs(a.rz - b.rz)) > STILL_EPS


def _xyz(s: Sample) -> tuple[float, float, float]:
    return (s.x, s.y, s.z)


def path_length(samples: list[Sample]) -> float:
    return sum(math.dist(_xyz(a), _xyz(b)) for a, b in zip(samples, samples[1:]))


def still_series(samples: list[Sample]) -> int | None:
    """Индекс начала ПЕРВОЙ неподвижной серии длиной не меньше STILL_S."""
    for start, first in enumerate(samples):
        for later in samples[start + 1 :]:
            if _differs(first, later):
                break
            if later.t - first.t >= STILL_S - 1e-9:
                return start
    return None


def duration(samples: list[Sample]) -> float | None:
    """От первого изменения позы до начала финальной неподвижной серии (>= STILL_S), с."""
    if len(samples) < 2:
        return None
    moved = next((s for s in samples if _differs(s, samples[0])), None)
    last = samples[-1]
    start = len(samples) - 1
    while start > 0 and not _differs(samples[start - 1], last):
        start -= 1
    if moved is None or last.t - samples[start].t < STILL_S - 1e-9 or samples[start].t < moved.t:
        return None
    return samples[start].t - moved.t


def to_segment(p: tuple[float, ...], a: tuple[float, ...], b: tuple[float, ...], *, line: bool = False) -> float:
    """Расстояние от точки до отрезка (``line`` — до всей прямой)."""
    ab = [q - w for q, w in zip(b, a)]
    length2 = sum(v * v for v in ab)
    t = sum((q - w) * v for q, w, v in zip(p, a, ab)) / length2 if length2 else 0.0
    if not line:
        t = min(max(t, 0.0), 1.0)
    return math.dist(p, [w + v * t for w, v in zip(a, ab)])


def deviation(samples: list[Sample], route: list[tuple[float, ...]]) -> float | None:
    """Наибольшее расстояние отсчёта до ломаной маршрута, мм."""
    if not samples:
        return None
    return max(min(to_segment(_xyz(s), a, b) for a, b in zip(route, route[1:])) for s in samples)


def spans(samples: list[Sample]) -> dict[str, list[float]]:
    return {
        name: [min(getattr(s, name) for s in samples), max(getattr(s, name) for s in samples)]
        for name in ("x", "y", "z", "rz")
        if samples
    }


def stop_numbers(after: list[Sample]) -> tuple[float, float] | None:
    """E: ``after`` начинается отсчётом записи стопа. (мс до неподвижной серии, путь мм)."""
    start = still_series(after)
    if start is None:
        return None
    return (after[start].t - after[0].t) * 1000, path_length(after[: start + 1])


def leave_numbers(after: list[Sample], a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, float] | None:
    """D: (мс, путь мм) до первого отсчёта дальше 3 мм от прямой a -> b."""
    for index, sample in enumerate(after):
        if to_segment(_xyz(sample), a, b, line=True) > DEVIATE_MM:
            return (sample.t - after[0].t) * 1000, path_length(after[: index + 1])
    return None


def standing_ms(after: list[Sample]) -> float | None:
    """Сколько рука простояла между остановкой и новым движением, мс."""
    start = still_series(after)
    if start is None:
        return None
    resumed = next((s for s in after[start + 1 :] if _differs(after[start], s)), None)
    return None if resumed is None else (resumed.t - after[start].t) * 1000


def missed_vertices(samples: list[Sample], route: list[tuple[float, ...]], tol: float) -> list[int]:
    """Номера вершин маршрута, к которым по порядку не подошёл ни один отсчёт ближе ``tol``."""
    index, missed = 0, []
    for number, vertex in enumerate(route):
        found = next((i for i in range(index, len(samples)) if math.dist(_xyz(samples[i]), vertex) <= tol), None)
        if found is None:
            missed.append(number)  # следующую вершину ищем с того же места
        else:
            index = found
    return missed


# =====================  ОБМЕН  ================================================
class Link(ModbusLink):
    """Связь x9: без повторов pymodbus и с коротким таймаутом, иначе зависшее чтение слепит клиента на ≈ 8 с.

    После отказа соединение закрывается: после сброса между запросами pymodbus сам не переподключается.
    """

    def __init__(self, port: int = PORT) -> None:
        self.client = ModbusTcpClient(HOST, port=port, timeout=LINK_TIMEOUT_S, retries=0)
        if not self.client.connect():
            raise ReaderError(f"нет соединения с {HOST}:{port} (запущена ли VRC?)")

    def read(self, addr: int, count: int = 1) -> list[int]:
        try:
            return super().read(addr, count)
        except ReaderError:
            self.client.close()
            raise

    def write(self, addr: int, value: int) -> None:
        try:
            super().write(addr, value)
        except ReaderError:
            self.client.close()
            raise


class Recorder:
    """Каждое чтение позы — отсчёт. Сторож зоны пишет STOP сразу, пока ``armed``."""

    def __init__(self, link: Any, clock: Callable[[], float]) -> None:
        self.link, self.clock = link, clock
        self.samples: list[Sample] = []
        self.parts: list[str] = []
        self.armed = True

    def new_part(self, label: str) -> int:
        self.parts.append(label)
        return len(self.samples)

    def __call__(self) -> Sample:
        arm = read_arm(self.link)  # отказ чтения: ReaderError, прогон обрывается
        sample = Sample(self.clock(), len(self.parts), *arm)
        self.samples.append(sample)
        why = outside(sample) if self.armed else None
        if why:
            cmd_stop(self.link)
            raise ReaderError(f"сторож: рука вышла из зоны больше чем на {WATCH_MM:g} мм ({why})")
        return sample


class Session:
    def __init__(self, link: Any, sleep: Callable[[float], None], clock: Callable[[], float]) -> None:
        self.link, self.sleep, self.clock = link, sleep, clock
        self.rec = Recorder(link, clock)
        self.seq = self.halt_number = 0

    def get(self, addr: int) -> int:
        return self.link.read(addr, 1)[0]

    def pump(self) -> Sample:
        sample = self.rec()
        self.sleep(POLL_S)
        return sample

    def ending(self) -> str:
        block = Block(read_all(self.link))
        state, reason, stopped = block.u(STATE), block.u(R_REASON), block.u(R_STOPPED)
        parts = [f"состояние «{STATES.get(state, state)}», STEP {block.u(STEP)}"]
        if reason:
            parts.append(f"причина {reason}: {REASONS.get(reason, '?')}")
        if reason in (3, 22, 23):
            parts.append(f"номер цели {block.u(R_TARGET)}")
        if stopped:
            parts.append(f"стоп: {STOPS.get(stopped, stopped)}")
        if state in (4, 5) and block.text():
            parts.append(f"текст: {block.text()}")
        return ", ".join(parts)

    def command(self, kind: int, arg: int = 0, spd: int = 0) -> int:
        self.seq = self.seq % 30000 + 1
        for addr, value in ((C_ARG, arg), (C_SPD, spd), (C_KIND, kind), (C_SEQ, self.seq)):  # номер — последним
            self.link.write(addr, value)
        return self.seq

    def _watch(self, alive: Callable[[], bool], on_sample: Callable[[Sample], None] | None, what: str) -> None:
        """Читать позу, пока ``alive``. Прогон обрывается, если молчит f2 (HB2_STALL_S) или программа и поза."""
        started = changed = beat2_at = self.clock()
        mark: tuple[Any, ...] = ()
        beat2: int | None = None
        while alive():
            sample = self.rec()
            if on_sample:
                on_sample(sample)
            current = self.get(HB_F2)
            if current != beat2:
                beat2, beat2_at = current, self.clock()
            elif self.clock() - beat2_at > HB2_STALL_S:
                raise ReaderError(
                    f"heartbeat задачи f2 стоит {HB2_STALL_S:g} с: программа встала или f2 не тикает. STOP на ходу не "
                    f"выполнится, рука доедет текущий ход — нажмите Stop в DRAStudio. {SERVO_WARNING}"
                )
            step, beat = self.link.read(STEP, 2)
            now = (step, beat, round(sample.x, 2), round(sample.y, 2), round(sample.z, 2), round(sample.rz, 2))
            if now != mark:
                mark, changed = now, self.clock()
            elif self.clock() - changed > STALL_S:
                raise ReaderError(
                    f"программа не отвечает {STALL_S:.0f} с, рука стоит: авария или программа встала. {SERVO_WARNING}"
                )
            if self.clock() - started > COMMAND_TIMEOUT_S:
                raise ReaderError(f"{what} не закончилась за {COMMAND_TIMEOUT_S:.0f} с. {SERVO_WARNING}")
            self.sleep(POLL_S)

    def part(
        self, label: str, kind: int, arg: int = 0, spd: int = 0, on_sample: Callable[[Sample], None] | None = None
    ) -> list[Sample]:
        """Одна команда роботу и все отсчёты за неё, включая неподвижный хвост."""
        first = self.rec.new_part(label)
        self.rec()
        seq = self.command(kind, arg, spd)

        def running() -> bool:
            if self.get(DONE) == seq:
                return False
            if self.get(STATE) != 2 and self.get(DONE) != seq:
                raise ReaderError(f"{label}: программа сменила состояние: {self.ending()}")
            return True

        self._watch(running, on_sample, f"команда «{label}»")
        until = self.clock() + STILL_S + 0.1
        while self.clock() < until:
            self.pump()
        code = self.get(CODE)
        if code != 1:
            text = Block(read_all(self.link)).text()
            raise ReaderError(f"{label}: робот: {CODES.get(code, f'код {code}')}{f' ({text})' if text else ''}")
        return self.rec.samples[first:]


class MidStop:
    """Пишет «стоп замера», когда по регистрам пройдена половина пути W -> goal."""

    def __init__(self, session: Session, goal: tuple[float, float, float]) -> None:
        self.s = session
        self.start = (*W_XY, Z_UP)
        self.goal = goal
        self.index: int | None = None  # номер отсчёта, на котором записан стоп

    def __call__(self, sample: Sample) -> None:
        if self.index is not None:
            return
        way = [g - a for g, a in zip(self.goal, self.start)]
        done = sum((p - a) * v for p, a, v in zip(_xyz(sample), self.start, way)) / sum(v * v for v in way)
        if done < 0.5:
            return
        self.s.halt_number = self.s.halt_number % 30000 + 1
        self.index = len(self.s.rec.samples) - 1
        self.s.link.write(C_HALT, self.s.halt_number)


def halt_result(s: Session) -> dict[str, Any]:
    r = s.link.read(R_HALT, 9)
    return {
        "seen_at": [_s16(v) / 10 for v in r[1:4]] if r[0] == 1 else None,
        "rest_at": [_s16(v) / 10 for v in r[4:7]],
        "verdict": r[7],  # 1 остановлена до цели, 2 стоп пришёл поздно, 0 не приходил
        "retargeted": r[8] == 1,
    }


def offset_rows(s: Session) -> list[dict[str, Any]]:
    rows = []
    for number, offset in enumerate(OFFSETS):
        words = s.link.read(R_OFF + 5 * number, 5)
        flag = words[4]
        error = [_s16(v) / 1000 for v in words[:4]] if flag else None
        rows.append({"offset": list(offset), "error": error, "in_tolerance": None if not flag else flag == 1})
    return rows


# =====================  ЧАСТИ ПРОГОНА  ========================================
def path_row(label: str, samples: list[Sample], route: list[tuple[float, ...]] | None) -> dict[str, Any]:
    """Строка таблицы частей: отклонение от ломаной маршрута (если она известна) и min/max по осям."""
    off = deviation(samples, route) if route else None
    return {
        "label": label,
        "duration_s": None,
        "deviation_mm": None if off is None else round(off, 3),
        "spans": spans(samples),
        "samples": len(samples),
        "missed": None,
    }


def measured_path(
    s: Session,
    label: str,
    kind: int,
    route: list[tuple[float, ...]],
    tol: float = VERTEX_TOL,
    *,
    keep_deviation: bool = False,
    **args: int,
) -> dict[str, Any]:
    samples = s.part(label, kind, **args)
    seconds = duration(samples)
    row = path_row(label, samples, route)
    row["duration_s"] = None if seconds is None else round(seconds, 3)
    missed = missed_vertices(samples, route, tol)
    if missed:  # маршрут пройден не весь
        row.update(duration_s=None, missed=[{"number": n, "point": list(route[n])} for n in missed])
        if not keep_deviation:  # у B отклонение и есть искомое: срез угла PASS на VRC неизвестен
            row["deviation_mm"] = None
    return row


def unmeasured(results: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in [*results["A"], results["B"]] if row and row["missed"]]


def run_parts(s: Session, results: dict[str, Any], out: Callable[[str], None]) -> None:
    w, bin_up = (*W_XY, Z_UP), (*BIN_XY, Z_UP)
    ups = [(*xy, Z_UP) for xy in PI_XY]
    s.part("в W", CMD_TO_W)
    for spd in SPEEDS:
        for number, xy in enumerate(PI_XY, 1):
            up, down = (*xy, Z_UP), (*xy, Z_DOWN)
            label = f"A P{number} {spd}%"
            row = measured_path(s, label, CMD_CYCLE, [w, up, down, up, bin_up], arg=number, spd=spd)
            results["A"].append(row)
            s.part("в W", CMD_TO_W)
            out(f"  {label} — {'НЕ ИЗМЕРЕНО: маршрут пройден не весь' if row['missed'] else 'готово'}")
    chain = [w, *ups, bin_up]
    results["B"] = measured_path(s, "B 30%", CMD_CHAIN, chain, VERTEX_TOL + PASS_OVERLAP, keep_deviation=True, spd=30)
    s.part("в W", CMD_TO_W)
    out(f"  B — {'НЕ ИЗМЕРЕНО: маршрут пройден не весь' if results['B']['missed'] else 'готово'}")
    c0 = (*W_XY, Z_BASE)
    shifted = [(c0[0] + o[0], c0[1] + o[1], c0[2] + o[2]) for o in OFFSETS]
    started = len(s.rec.samples)
    try:
        s.part("C", CMD_OFFSETS)
    finally:  # что успело измериться, попадает в отчёт и при обрыве
        with contextlib.suppress(ReaderError, OSError):  # не подменять причину обрыва
            results["C"] = offset_rows(s)
    legs = [point for target in shifted for point in (c0, target)]
    results["other"].append(path_row("C", s.rec.samples[started:], [w, *legs, c0, w]))
    out("  C — готово")

    stop = MidStop(s, ups[0])
    samples = s.part("D", CMD_RETARGET, on_sample=stop)
    info = halt_result(s)
    got, route, stood = None, None, None
    if stop.index is not None and info["verdict"] == 1 and info["retargeted"]:
        got = leave_numbers(s.rec.samples[stop.index :], w, ups[0])
        stood = standing_ms(s.rec.samples[stop.index :])
        route = [w, tuple(info["rest_at"]), ups[2], w]  # место остановки — из регистров робота, ×0.1
    results["D"] = {**info, "ms": got and round(got[0]), "path_mm": got and round(got[1], 1)}
    results["D"]["standing_ms"] = stood and round(stood)
    results["other"].append(path_row("D", samples, route))
    out("  D — готово")

    for spd in SPEEDS:
        for number in range(1, E_REPEATS + 1):
            label = f"E {spd}% №{number}"
            stop = MidStop(s, ups[2])
            samples = s.part(label, CMD_STOP_MEASURE, spd=spd, on_sample=stop)
            info = halt_result(s)
            got = None
            if stop.index is not None and info["verdict"] == 1:
                got = stop_numbers(s.rec.samples[stop.index :])
            results["E"].append(
                {**info, "label": label, "ms": got and round(got[0]), "path_mm": got and round(got[1], 1)}
            )
            results["other"].append(path_row(label, samples, [w, ups[2]]))
            out(f"  {label} — готово")


# =====================  ОТЧЁТ  ================================================
def _show(value: Any) -> str:
    return NOT_MEASURED if value is None else str(value)


def _span(spans_of: dict[str, list[float]], name: str) -> str:
    return f"{spans_of[name][0]}…{spans_of[name][1]}" if name in spans_of else NOT_MEASURED


def tables(results: dict[str, Any]) -> list[str]:
    lines = [
        "| часть | длительность, с | от маршрута, мм (макс) | X | Y | Z | RZ |",
        "|" + "---|" * 7,
    ]
    timed = [*results["A"], *([results["B"]] if results["B"] else [])]
    for row in [*timed, *results["other"]]:
        seconds = _show(row["duration_s"]) if row in timed else "—"
        cells = [row["label"], seconds, _show(row["deviation_mm"])]
        cells += [_span(row["spans"], name) for name in ("x", "y", "z", "rz")]
        lines.append("| " + " | ".join(cells) + " |")
    for row in unmeasured(results):
        points = ", ".join(f"{m['number']} ({', '.join(f'{v:g}' for v in m['point'])})" for m in row["missed"])
        word = "вершину" if len(row["missed"]) == 1 else "вершины"
        kept = row["deviation_mm"] is not None
        what = "длительность не измерена, «от маршрута» оставлено" if kept else NOT_MEASURED
        lines += ["", f"{row['label']}: {what} — рука не прошла {word} {points}."]
    lines += ["", "C: приход против «точка + смещение», по геттерам робота, допуск 0.1:", ""]
    lines += ["| смещение X, Y, Z, RZ | ошибка X | Y | Z | RZ | приход |", "|" + "---|" * 6]
    for row in results["C"]:
        error = row["error"] or [None] * 4
        verdict = {None: NOT_MEASURED, True: "в допуске", False: "РАСХОДИТСЯ"}[row["in_tolerance"]]
        cells = [", ".join(f"{v:+d}" for v in row["offset"]), *(_show(v) for v in error), verdict]
        lines.append("| " + " | ".join(cells) + " |")
    retarget = results["D"]
    if retarget:
        lines += [
            "",
            f"D: смена цели на ходу — {_show(retarget['ms'])} мс, из них {_show(retarget['standing_ms'])} мс рука "
            f"стояла (проба сама ждала покоя перед новым ходом); путь {_show(retarget['path_mm'])} мм "
            f"(от записи команды до ухода с прямой W → P1 дальше 3 мм).",
        ]
    lines += ["", "| E: стоп замера на середине W → P3 | до покоя, мс | путь, мм |", "|---|---|---|"]
    for row in results["E"]:
        lines.append(f"| {row['label']} | {_show(row['ms'])} | {_show(row['path_mm'])} |")
    return lines


def save_report(data: dict[str, Any], lines: list[str], rec: Recorder) -> Path:
    stamp = f"{time.strftime('%Y-%m-%d_%H%M%S')}_x{PROBE}"
    folder, number = REPORTS / stamp, 1
    while folder.exists():
        number += 1
        folder = REPORTS / f"{stamp}_{number}"
    folder.mkdir(parents=True)
    with (folder / "samples.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["perf_counter_s", "part", "label", "x", "y", "z", "rz", "j1", "j2", "j3", "j4"])
        for sample in rec.samples:
            label = rec.parts[sample.part - 1] if sample.part else ""
            writer.writerow([f"{sample.t:.6f}", sample.part, label, *sample[2:]])
    (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


# =====================  ПРОГОН  ===============================================
def _check_registers(s: Session) -> tuple[tuple[float, ...], list[float]]:
    """Рука в покое, регистры сходятся с моделью и программой — иначе отказ. Ничего не пишет."""
    program = [_s16(v) / 10 for v in s.link.read(R_START, 4)]
    first = read_arm(s.link)
    s.sleep(0.3)
    arm = read_arm(s.link)
    if max(abs(a - b) for a, b in zip(first, arm)) > STILL_EPS:
        raise ReaderError("GO не записан: рука не в покое (регистры позы меняются)")
    bad = model_mismatch(arm, program)
    if bad:
        raise ReaderError("GO не записан: системные регистры не сходятся с моделью. " + "; ".join(bad))
    return arm, program


def _heartbeats(s: Session) -> None:
    """Обе задачи тикают. Без f2 регистр STOP на ходу никто не выполняет. Ничего не пишет."""
    first, second = s.get(HB_F1), s.get(HB_F2)
    s.sleep(0.5)
    if s.get(HB_F1) == first:
        raise ReaderError("GO не записан: heartbeat не растёт — программа не запущена")
    if s.get(HB_F2) == second:
        raise ReaderError(
            "GO не записан: heartbeat f2 не растёт — задача регистров не тикает, STOP на ходу не выполнится"
        )


def _confirm(s: Session, ask: Callable[[str], str], out: Callable[[str], None]) -> tuple[float, ...]:
    probe_id, state = s.link.read(BASE, 2)
    if probe_id == PROBE and state in (4, 5):
        raise ReaderError(f"программа не ждёт GO: {s.ending()}. Исправьте и перезапустите программу")
    _ready(s.link, PROBE)
    _heartbeats(s)
    _, program = _check_registers(s)
    out(f"Проба x9. Только Virtual Robot ({HOST}:{PORT}). Поза на старте программы, X/Y/Z/RZ:")
    out("  " + " / ".join(f"{v:.1f}" for v in program))
    out("  Робот ездит по всей зоне: X 250…450, Y −250…100, Z −80…−10, RZ старт ± 20°; скорости 10 и 30 %.")
    out("  Части: A цикл на 10 и 30 %, B цепочка PASS, C смещения, D смена цели на ходу, E стоп на ходу.")
    out(f"  Ожидаемое время прогона: {EXPECTED_TIME}.")
    out("  Проба сама включит серво (RobotServoOn) и в конце его не выключит.")
    out("  Стоп: кнопка Stop в DRAStudio или команда stop из другой консоли. Ctrl+C здесь через uv не проверен.")
    try:
        answer = ask("Наберите yes, чтобы проба включила серво и робот поехал: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        raise ReaderError("отменено: нужно набрать yes. Ничего не записано")
    _ready(s.link, PROBE)  # пока человек думал, всё могло измениться
    _heartbeats(s)
    arm, _ = _check_registers(s)
    return arm


def _write_stop(link: Any) -> tuple[bool, str]:
    """Несколько попыток: ни второй Ctrl+C, ни чужой ответ в сокете не должны сорвать STOP."""
    error: object = None
    for _ in range(5):
        try:
            cmd_stop(link)
            return True, "STOP записан."
        except KeyboardInterrupt:
            error = "Ctrl+C"
        except Exception as exc:  # noqa: BLE001 - любая причина: пробуем ещё и сообщаем
            error = exc
    return False, f"STOP записать НЕ удалось: {error}. Нажмите Stop в DRAStudio."


def at_rest(tail: list[Sample]) -> bool:
    """За последние STILL_S секунд поза не менялась."""
    if not tail or tail[-1].t - tail[0].t < STILL_S:
        return False
    return not any(_differs(tail[-1], s) for s in tail if tail[-1].t - s.t <= STILL_S)


def _wait_end(s: Session, stopped: bool, out: Callable[[str], None]) -> str:
    """После обрыва: пока STOP не записан — писать снова; читать позу до конца программы и покоя руки."""
    s.rec.armed = False
    first = s.rec.new_part("после STOP")
    until = s.clock() + END_WAIT_S
    late = ""
    while s.clock() < until:
        try:
            if not stopped:
                cmd_stop(s.link)
                stopped, late = True, "STOP записан после восстановления связи. "
                out(late.strip())
                until = s.clock() + END_WAIT_S  # на остановку время считается от записи
            s.pump()
            if s.get(STATE) != 2 and at_rest(s.rec.samples[first:]):
                break
        except KeyboardInterrupt:
            if stopped:  # STOP уже в регистре: второй Ctrl+C кончает ожидание
                return f"{late}Ожидание прервано вторым Ctrl+C."
        except Exception:  # noqa: BLE001 - отказ не обрывает ни повторы STOP, ни запись доезда
            with contextlib.suppress(KeyboardInterrupt):
                s.sleep(POLL_S)
    if not stopped:
        late = "STOP так и не записан: нажмите Stop в DRAStudio. "
        out(late.strip())
    try:
        returned = s.get(R_RETURN)
        return f"{late}Программа: {s.ending()}. Возврат: {RETURNS.get(returned, 'не выполнялся')}."
    except KeyboardInterrupt:
        return f"{late}Ожидание прервано вторым Ctrl+C."
    except Exception as exc:  # noqa: BLE001 - отчёт всё равно сохраняется
        return f"{late}Состояние после STOP прочитать не удалось ({exc})."


def at_home(arm: tuple[float, ...], home: tuple[float, ...]) -> bool:
    """X, Y, Z, RZ там же, где до GO."""
    return all(abs(a - b) <= HOME_TOL for a, b in zip(arm[:4], home[:4]))


def _position(s: Session, home: tuple[float, ...]) -> str:
    """Где рука. Не бросает: нет свежего чтения — последний отсчёт и это сказано."""
    note = ""
    try:
        arm = read_arm(s.link)
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
        if not s.rec.samples:
            return f"Положение руки прочитать не удалось ({exc!r}): проверьте её в DRAStudio."
        arm, note = tuple(s.rec.samples[-1][2:]), " (последний отсчёт: свежий прочитать не удалось)"
    x, y, z, rz, j1, j2, j3, j4 = arm
    text = f"Рука: X {x} Y {y} Z {z} RZ {rz} (J1 {j1} J2 {j2} J3 {j3} J4 {j4}){note}."
    if at_home(arm, home):
        return f"{text} В старте."
    off = math.dist(arm[:3], home[:3])
    return (
        f"{text} ВНИМАНИЕ: рука НЕ в старте: {off:.1f} мм, RZ на {rz - home[3]:+.1f}°. "
        "Верните её в старт до следующего Run."
    )


def run(
    link: Any,
    *,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.perf_counter,
) -> tuple[Path, bool]:
    """Все части. Отсчёты и отчёт сохраняются и при обрыве. Возврат: папка, дошёл ли до конца и всё ли измерено."""
    s = Session(link, sleep, clock)
    home = _confirm(s, ask, out)
    for addr in (C_HALT, C_ARG, C_SPD, C_KIND, C_SEQ):
        link.write(addr, 0)
    results: dict[str, Any] = {"A": [], "B": None, "C": [], "D": None, "E": [], "other": []}
    data: dict[str, Any] = {"probe": PROBE, "start_registers": list(home), "results": results}
    summary: list[str] = []
    done = False
    reason = "непредвиденная ошибка клиента"
    try:
        s.rec.new_part("GO")
        s.rec()
        link.write(GO, 1)  # GO — последним
        deadline = clock() + 15
        while s.get(STATE) != 2:
            if s.get(STATE) in (3, 4, 5) or clock() > deadline:
                raise ReaderError(f"проба не начала работу после GO: {s.ending()}")
            s.pump()
        run_parts(s, results, out)
        s.rec.new_part("конец: возврат в старт")
        s.command(CMD_END)
        s._watch(lambda: s.get(STATE) == 2, None, "команда «конец»")
        until = clock() + STILL_S + 0.1
        while clock() < until:
            s.pump()
        returned = s.get(R_RETURN)
        if s.get(STATE) != 3 or returned not in (1, 5):
            raise ReaderError(f"конец прогона: {RETURNS.get(returned, returned)}; {s.ending()}")
        if not at_home(s.rec.samples[-1][2:6], home):
            raise ReaderError("конец прогона: по регистрам рука не в старте")
        summary.append(f"Конец: {RETURNS[returned]}. Серво осталось включённым.")
        done = True
    except KeyboardInterrupt:
        reason = "прервано Ctrl+C"
    except (ReaderError, OSError) as exc:
        reason = str(exc)
    except Exception as exc:
        reason = f"непредвиденная ошибка клиента: {exc!r}"
        raise
    finally:
        if not done:  # любой незаконченный прогон: STOP и предупреждение о серво
            stopped, text = _write_stop(link)
            reason = f"{reason.rstrip('.')}. {text}"
            if SERVO_WARNING not in reason:
                reason += f" {SERVO_WARNING}"
            out(f"ПРОГОН ПРЕРВАН: {reason}")
            reason += f" {_wait_end(s, stopped, out)}"
            summary.insert(0, f"ПРОГОН ПРЕРВАН: {reason}")
            data["aborted"] = reason
        position = _position(s, home)
        out(position)
        skipped = [row["label"] for row in unmeasured(results)]
        if skipped:
            summary.append(f"ПРОГОН НЕ ЗАСЧИТАН: не измерено — {', '.join(skipped)}: маршрут пройден не весь.")
        data.update(completed=done and not skipped, position=position, spans=spans(s.rec.samples), not_measured=skipped)
        rate = len(s.rec.samples) / max(s.rec.samples[-1].t - s.rec.samples[0].t, 1e-9) if s.rec.samples else 0
        lines = ["# Проба x9 «большие движения» (VRC)", "", *summary, position, "", *tables(results), ""]
        whole = ", ".join(f"{name.upper()} {_span(data['spans'], name)}" for name in ("x", "y", "z", "rz"))
        lines.append(f"За весь прогон: {whole}.")
        lines += [f"Отсчётов {len(s.rec.samples)} (клиент читал ≈ {rate:.0f} раз в секунду).", "", *NOTES]
        folder = save_report(data, lines, s.rec)
        out("\n".join(lines))
        out(f"отчёт: {folder}")
    return folder, done and not skipped


# =====================  CLI  ==================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"Проба x9. Только {HOST}:{PORT}, unit {UNIT}.", allow_abbrev=False)
    parser.add_argument("cmd", choices=("run", "stop"), help="run — все части; stop — записать STOP")
    parser.add_argument("--host", default=HOST, help="разрешён только 127.0.0.1")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    link = None
    try:
        check_host(args.host)
        link = Link()
        if args.cmd == "stop":
            stopped, text = _write_stop(link)
            print("STOP записан (0x1607 = 1)." if stopped else text)
            return 0 if stopped else 1
        _, done = run(link)
        return 0 if done else 1
    except ReaderError as exc:
        print(f"ОТКАЗ: {exc}", file=sys.stderr)
        return 1
    finally:
        if link is not None:
            link.close()


if __name__ == "__main__":
    raise SystemExit(main())
