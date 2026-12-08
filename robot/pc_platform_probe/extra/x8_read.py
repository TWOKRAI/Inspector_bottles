"""x8 «баланс»: клиент для ``x8_balance.lua`` и Modbus-сервер, в который ходит f3.

ЕСТЬ ДВИЖЕНИЕ. Только Virtual Robot на ``127.0.0.1:504`` (unit 2). Другой адрес — отказ.
Сервер для ``ConnectMBC`` слушает только ``127.0.0.1:5031``. Порт занят — отказ до GO.

Порядок: вставить ``x8_balance.lua`` в ``main.lua``, нажать Run, затем::

    python x8_read.py run              # спросит yes; вся матрица, один отчёт
    python x8_read.py run --no-mbc     # без сервера и без клеток MBC
    python x8_read.py stop             # STOP из другого окна; быстрее — кнопка Stop в DRAStudio

Матрица: отдача позы (выкл, по запросу, 5/10/20 Гц, каждый такт f2) × ConnectMBC (выкл, вкл).
Частоты 5/10/20 Гц задаёт ПК: шлёт запрос по своим часам и не шлёт новый, пока нет ответа.
Режим «sysreg»: робот позу не публикует, ПК во время хода читает FC3 системные регистры порта 504
(``0x00F0`` X, ``0x00F2`` Y, ``0x0168`` J1, ``0x016A`` J2, ``0x016E`` J4; DW, младшее слово первым, ×0.001).
Только чтение: в эти адреса клиент не пишет.

Отчёт: ``extra/reports/<дата>_<время>_x8/`` (``report.md``, ``report.json``) — один на прогон.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from extra_read import BASE, CHUNK, GO, HOST, PORT, SIZE, STATE, UNIT, ModbusLink, ReaderError
from motion_read import REASONS, RETURNS, STALL_S, STATES, STEP, STOPS, Block, _ready, cmd_stop

PROBE = 8
REPORTS = Path(__file__).resolve().parent / "reports"
MBC_HOST, MBC_PORT = "127.0.0.1", 5031
MBC_ADDR, MBC_SERIES_ADDR = 0x1000, 0x1001
C_PERIOD, C_REQ, C_MBC, C_HALT, C_KIND, C_SEQ = range(0x1620, 0x1626)
ANS, POSE, HALTACK, DONE, CODE, MOVING = 0x1630, 0x1631, 0x1636, 0x1638, 0x1639, 0x163A
# системные регистры контроллера: ТОЛЬКО чтение. Адреса по замеру соседней сессии, на VRC проверен лишь X
SYS_XY, SYS_XY_COUNT = 0x00F0, 4  # X, Y
SYS_JOINTS, SYS_JOINTS_COUNT = 0x0168, 8  # J1, J2, (J3 не проверен), J4
SYS_SCALE = 0.001
R_CHAIN, R_HALT, R_COST, R_MBC = 0x1640, 0x1650, 0x1660, 0x1670
CMD_CHAIN, CMD_HALT, CMD_COSTS, CMD_MBC, CMD_END = 1, 2, 3, 4, 9

# (ключ, название, «каждый N-й такт f2», интервал запросов ПК в с; None — не спрашивать)
SETTINGS: tuple[tuple[str, str, int, float | None], ...] = (
    ("off", "выкл", 0, None),
    ("sysreg", "sysreg: ПК читает сам", 0, None),
    ("request", "по запросу", 0, 0.0),
    ("5hz", "5 Гц", 0, 0.2),
    ("10hz", "10 Гц", 0, 0.1),
    ("20hz", "20 Гц", 0, 0.05),
    ("tick", "каждый такт f2", 1, 0.2),  # здесь запросы нужны только для задержки ответа
)
CHAINS = 3
FAR_OFF_MM = 40.0
POLL_S, FAST_POLL_S = 0.02, 0.005
HALT_DELAY_S = 0.25  # через сколько после начала хода +40 мм слать «стоп замера»
ANSWER_TIMEOUT_S, COMMAND_TIMEOUT_S = 2.0, 60.0
EXPECTED_TIME = "3–5 минут (оценка по расчёту, на VRC ещё не мерялась)"
NOT_MEASURED = "не измерено"

OWN_REASONS = REASONS | {
    2: "стартовая поза за краем: нужно (|X|+50)² + (|Y|+50)² ≤ 590²",
    15: "RobotHand не 0 и не 1",
    16: "стартовый X меньше 0",
}
CODES = {
    2: "ошибка вызова на роботе",
    3: "STOP",
    4: "поза не успокоилась",
    5: "рука не в старте или поза не читается",
    6: "MotionStop не остановил: стоп увиден далеко от цели, а рука дошла",
    7: "ход +40 мм не сдвинул руку (серво выключено?)",
}
# поза в регистрах с шагом 0.1 мм: допуск робота 0.05 на ось даёт после округления до 0.17 мм по трём осям
AT_START_MM = 0.2
END_WAIT_S = 10.0  # сколько ждать конца программы после STOP
SERVO_WARNING = "Серво может быть ещё включено: проверьте DRAStudio и нажмите там Stop."


def check_host(host: str) -> None:
    if host != HOST:
        raise ReaderError(f"адрес {host!r} запрещён: x8 работает только с {HOST} (Virtual Robot). Ничего не отправлено")


# =====================  СЕРВЕР ДЛЯ ConnectMBC  ================================
def _listening(port: int) -> bool:
    try:
        socket.create_connection((MBC_HOST, port), timeout=0.3).close()
    except OSError:
        return False
    return True


class MbcServer:
    """Modbus TCP (FC3, FC6, FC16) только на 127.0.0.1. Отдаёт случайный токен: по нему видно,
    что робот попал именно сюда. Порт занят — ``ReaderError``, чужой сервер своим не считаем.
    """

    def __init__(self, port: int = MBC_PORT, *, clock: Callable[[], float] = time.perf_counter) -> None:
        busy = (
            f"порт {MBC_HOST}:{port} занят (возможно, сервер соседней пробы y3_server.py). Остановите его "
            "или запустите с --no-mbc. Ничего не отправлено"
        )
        if port and _listening(port):
            raise ReaderError(busy)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((MBC_HOST, port))
            sock.listen(4)
        except OSError as exc:
            sock.close()
            raise ReaderError(busy) from exc
        sock.settimeout(0.2)
        self.port: int = sock.getsockname()[1]
        self.token = random.randint(1000, 30000)
        self.requests = 0
        self.series: list[float] = []  # метки чтений серии, по часам ПК
        self.clock = clock
        self._sock = sock
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def value(self, addr: int) -> int:
        self.requests += 1
        if addr == MBC_SERIES_ADDR:
            self.series.append(self.clock())
        return self.token if addr in (MBC_ADDR, MBC_SERIES_ADDR) else 0

    def call_ms(self) -> float | None:
        """Средний интервал между чтениями серии: столько стоит один ReadMBC в простое."""
        if len(self.series) < 2:
            return None
        return (self.series[-1] - self.series[0]) * 1000 / (len(self.series) - 1)

    def answer(self, pdu: bytes) -> bytes:
        fc = pdu[0]
        if fc == 3 and len(pdu) >= 5:
            addr, count = struct.unpack(">HH", pdu[1:5])
            if 1 <= count <= 125:
                values = [self.value(addr)] + [0] * (count - 1)
                return struct.pack(f">BB{count}H", fc, count * 2, *values)
        if fc in (6, 16) and len(pdu) >= 5:
            self.requests += 1
            return pdu[:5]
        return bytes([fc | 0x80, 1])

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buffer = b""
        try:
            conn.settimeout(0.2)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            while not self._closed.is_set():
                try:
                    chunk = conn.recv(260)
                except TimeoutError:
                    continue
                if not chunk:
                    return
                buffer += chunk
                while len(buffer) >= 7:
                    tid, proto, length, unit = struct.unpack(">HHHB", buffer[:7])
                    if not 2 <= length <= 254:
                        return
                    if len(buffer) < 6 + length:
                        break
                    reply = self.answer(buffer[7 : 6 + length])
                    buffer = buffer[6 + length :]
                    conn.sendall(struct.pack(">HHHB", tid, proto, len(reply) + 1, unit) + reply)
        except OSError as exc:
            if not self._closed.is_set():
                print(f"сервер MBC: соединение оборвано ({exc})", file=sys.stderr)
        finally:
            conn.close()

    def close(self) -> None:
        self._closed.set()
        self._sock.close()
        self._thread.join(timeout=1)


# =====================  ОБМЕН С ПРОБОЙ  =======================================
def _i32(lo: int, hi: int) -> int:
    value = lo | hi << 16
    return value - 0x100000000 if value >= 0x80000000 else value


def _s16(value: int) -> int:
    return value - 0x10000 if value >= 0x8000 else value


def _median(values: list[float]) -> float:
    return sorted(values)[len(values) // 2]


def read_all(link: Any) -> list[int]:
    regs: list[int] = []
    for offset in range(0, SIZE, CHUNK):
        regs += link.read(BASE + offset, min(CHUNK, SIZE - offset))
    return regs


class Session:
    def __init__(self, link: Any, sleep: Callable[[float], None], clock: Callable[[], float]) -> None:
        self.link, self.sleep, self.clock = link, sleep, clock
        self.seq = self.req = self.halt_number = 0
        self.seen: tuple[int, int] | None = None
        self.seen_at = self.checked_at = clock()

    def get(self, addr: int) -> int:
        return self.link.read(addr, 1)[0]

    def alive(self, expect: int = 2) -> None:
        """Раз в 0.5 с: программа в нужном состоянии, heartbeat или STEP меняются."""
        now = self.clock()
        if now - self.checked_at < 0.5:
            return
        self.checked_at = now
        state, step, beat = self.link.read(STATE, 3)
        if state != expect and not (self.seq and self.get(DONE) == self.seq):
            raise ReaderError(f"программа сменила состояние: {self.ending()}")
        if (step, beat) != self.seen:
            self.seen, self.seen_at = (step, beat), now
        elif now - self.seen_at > STALL_S:
            raise ReaderError(
                f"программа не отвечает {STALL_S:.0f} с (STEP {step}, heartbeat стоит): она встала или в аварии. "
                f"{SERVO_WARNING}"
            )

    def ending(self) -> str:
        block = Block(read_all(self.link))
        state, reason, stopped = block.u(STATE), block.u(0x1608), block.u(0x1609)
        parts = [f"состояние «{STATES.get(state, state)}», STEP {block.u(STEP)}"]
        if reason:
            parts.append(f"причина: {OWN_REASONS.get(reason, reason)}")
        if stopped:
            parts.append(f"стоп: {STOPS.get(stopped, stopped)}")
        if state in (4, 5) and block.text():
            parts.append(f"текст: {block.text()}")
        return ", ".join(parts)

    def command(self, kind: int) -> int:
        self.seq = self.seq % 30000 + 1
        self.link.write(C_KIND, kind)
        self.link.write(C_SEQ, self.seq)  # номер — последним
        self.seen_at = self.checked_at = self.clock()
        return self.seq

    def wait(self, seq: int, pump: Callable[[], None] | None = None) -> None:
        started = self.clock()
        while self.get(DONE) != seq:
            self.alive()
            if pump:
                pump()
            if self.clock() - started > COMMAND_TIMEOUT_S:
                raise ReaderError(f"команда не закончилась за {COMMAND_TIMEOUT_S:.0f} с. {SERVO_WARNING}")
            self.sleep(FAST_POLL_S if pump else POLL_S)
        code = self.get(CODE)
        if code != 1:
            text = Block(read_all(self.link)).text()
            raise ReaderError(f"робот: {CODES.get(code, f'код {code}')}{f' ({text})' if text else ''}")


class Requester:
    """Запросы позы во время замеряемого хода. Новый — не раньше интервала и не раньше ответа."""

    def __init__(self, session: Session, interval: float) -> None:
        self.session, self.interval = session, interval
        self.pending: tuple[int, float] | None = None
        self.next_at = 0.0
        self.samples: list[float] = []  # мс, только ответы, замеченные пока ход ещё шёл
        self.sent = self.late = self.lost = 0  # отправлено, принято после хода, без ответа

    def _closed(self) -> bool:
        """Судьба ждущего запроса: ответ в ходе, ответ после хода или без ответа."""
        s = self.session
        number, sent = self.pending
        if s.get(ANS) == number:
            took = s.clock() - sent
            if s.get(MOVING) == 1:
                self.samples.append(took * 1000)
            else:
                self.late += 1
        elif s.clock() - sent > ANSWER_TIMEOUT_S:
            self.lost += 1
        else:
            return False
        self.pending = None
        return True

    def __call__(self) -> None:
        s = self.session
        if self.pending and not self._closed():
            return
        if s.get(MOVING) == 1 and s.clock() >= self.next_at:
            s.req = s.req % 30000 + 1
            sent = s.clock()
            s.link.write(C_REQ, s.req)
            self.pending = (s.req, sent)
            self.next_at = sent + self.interval
            self.sent += 1

    def finish(self) -> None:
        """Ход кончен: дождаться судьбы последнего запроса, чтобы он не попал в следующий ход."""
        while self.pending and not self._closed():
            self.session.sleep(FAST_POLL_S)
        self.next_at = 0.0


class SysregReader:
    """Режим «sysreg»: во время замеряемого хода читает системные регистры. Робот позу не публикует.

    Не прочиталось — причина запоминается, чтение прекращается, прогон идёт дальше.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self.times: list[float] = []  # мс на один FC3
        self.moves: list[dict[str, Any]] = []
        self.current: list[tuple[float, dict[str, float]]] = []
        self.rest: list[dict[str, float]] = []
        self.error: str | None = None

    def read(self) -> dict[str, float] | None:
        if self.error:
            return None
        link, clock = self.session.link, self.session.clock
        try:
            t0 = clock()
            xy = link.read(SYS_XY, SYS_XY_COUNT)
            t1 = clock()
            joints = link.read(SYS_JOINTS, SYS_JOINTS_COUNT)
            t2 = clock()
        except ReaderError as exc:
            self.error = str(exc)
            return None
        self.times += [(t1 - t0) * 1000, (t2 - t1) * 1000]
        words = {"x": xy[0:2], "y": xy[2:4], "j1": joints[0:2], "j2": joints[2:4], "j4": joints[6:8]}
        return {name: round(_i32(lo, hi) * SYS_SCALE, 3) for name, (lo, hi) in words.items()}

    def __call__(self) -> None:
        if self.session.get(MOVING) != 1:
            return
        sample = self.read()
        if sample:
            self.current.append((self.session.clock(), sample))

    def end_move(self, kind: str) -> None:
        samples, self.current = self.current, []
        if not samples:
            return
        seconds = samples[-1][0] - samples[0][0]
        values = [s for _, s in samples]
        changes = sum(a["x"] != b["x"] for a, b in zip(values, values[1:]))
        self.moves.append(
            {
                "kind": kind,
                "reads": len(samples),
                "reads_per_s": round((len(samples) - 1) / seconds, 1) if seconds > 0 else None,
                "distinct_x": len({v["x"] for v in values}),
                "changes_per_s": round(changes / seconds, 1) if seconds > 0 else None,
                "x_min": min(v["x"] for v in values),
                "x_max": max(v["x"] for v in values),
                "changed": sorted(name for name in values[0] if len({v[name] for v in values}) > 1),
            }
        )

    def compare_at_rest(self) -> None:
        """Рука стоит: позу пробы берём обычным запросом и сравниваем X, Y с системными регистрами."""
        s = self.session
        s.req = s.req % 30000 + 1
        s.link.write(C_REQ, s.req)
        until = s.clock() + ANSWER_TIMEOUT_S
        while s.get(ANS) != s.req:
            if s.clock() > until:
                return
            s.sleep(FAST_POLL_S)
        x, y = (_s16(v) / 10 for v in s.link.read(POSE, 2))
        sample = self.read()
        if sample:
            self.rest.append({"dx_mm": round(sample["x"] - x, 3), "dy_mm": round(sample["y"] - y, 3)})

    def result(self) -> dict[str, Any]:
        return {
            "error": self.error,
            "fc3_ms": round(_median(self.times), 2) if self.times else None,
            "fc3_max_ms": round(max(self.times), 2) if self.times else None,
            "moves": self.moves,
            "rest": self.rest,
        }


def chain(s: Session, pump: Callable[[], None] | None) -> dict[str, int]:
    s.wait(s.command(CMD_CHAIN), pump)
    r = s.link.read(R_CHAIN, 9)
    return {
        "ms": _i32(r[0], r[1]),
        "pub": r[2],
        "answers": r[3],
        "mbc_ok": _i32(r[4], r[5]),
        "mbc_bad": r[6],
        "f2": r[7],
        "f3": r[8],
    }


def halt(s: Session, pump: Callable[[], None] | None) -> dict[str, Any]:
    seq = s.command(CMD_HALT)
    while s.get(MOVING) != 1 and s.get(DONE) != seq:
        s.alive()
        s.sleep(FAST_POLL_S)
    until = s.clock() + HALT_DELAY_S
    while s.clock() < until:
        if pump:
            pump()
        s.sleep(FAST_POLL_S)
    s.halt_number = s.halt_number % 30000 + 1
    sent = s.clock()
    s.link.write(C_HALT, s.halt_number)
    echo = rest = None
    while rest is None and s.get(DONE) != seq:
        if echo is None and s.get(HALTACK) == s.halt_number:
            echo = (s.clock() - sent) * 1000
        if echo is not None and s.get(MOVING) == 0:
            rest = (s.clock() - sent) * 1000
        s.alive()
        if pump:
            pump()
        s.sleep(FAST_POLL_S)
    s.wait(seq)
    seen, seen_x, rest_x, confirm, step = s.link.read(R_HALT, 5)
    result: dict[str, Any] = dict.fromkeys(("echo_ms", "path_mm", "rest_upper_ms", "step_ms", "seen_at_mm"))
    result["note"] = ""
    if seen != 1:
        result["note"] = "стоп опоздал или не увиден"
        return result
    result["seen_at_mm"], end = _s16(seen_x) / 10, _s16(rest_x) / 10
    if end >= FAR_OFF_MM - 0.05:
        result["note"] = "стоп опоздал: рука дошла до цели"
        return result
    result["path_mm"] = round(end - result["seen_at_mm"], 1)
    if echo is not None:
        result["echo_ms"] = round(echo)
    if rest is not None:
        result["rest_upper_ms"], result["step_ms"] = round(rest - confirm), step
    return result


def rest_text(upper: int | None, step: int | None) -> str:
    """«До покоя» — только верхняя граница: рука встала не позже. Точность не лучше шага цикла."""
    if upper is None:
        return NOT_MEASURED
    if upper < 0:
        return f"{NOT_MEASURED} (расчёт дал {upper} мс)"
    return f"≤ {upper} (шаг {step})"


def costs(s: Session) -> dict[str, float]:
    s.wait(s.command(CMD_COSTS))
    r = s.link.read(R_COST, 9)
    get_n, wr_n, timer_n = r[0], r[3], r[6]
    timer = _i32(r[7], r[8]) / (timer_n + 1)  # серия: timer_n вызовов и замыкающий
    return {
        "timer_read_ms": round(timer, 3),
        "getters_ms": round(max(_i32(r[1], r[2]) - timer, 0) / get_n, 3),
        "writes_ms": round(max(_i32(r[4], r[5]) - timer, 0) / wr_n, 3),
        "getters_n": get_n,
        "writes_n": wr_n,
        "timer_n": timer_n,
    }


def mbc_check(s: Session, server: Any) -> tuple[str | None, str]:
    """(почему клетки MBC пропускаются или None, строка для отчёта)."""
    s.link.write(C_MBC, 1)
    s.sleep(0.1)
    s.wait(s.command(CMD_MBC))
    state, token, _connects, _closes, _bad, done = s.link.read(R_MBC, 6)
    why = None
    if state == 4:
        why = "на платформе нет ConnectMBC / ReadMBC / CloseMBC"
    elif state == 2:
        why = f"робот не подключился к {MBC_HOST}:{MBC_PORT} (ConnectMBC не удался)"
    elif state != 1:
        why = "робот подключился, но чтение не прошло"
    elif token != server.token or not server.requests:
        why = f"на {MBC_HOST}:{MBC_PORT} робот попал не в сервер этого клиента"
    if why:
        s.link.write(C_MBC, 0)
        return why, f"MBC: клетки пропущены — {why}."
    per = server.call_ms()
    cost = NOT_MEASURED if per is None else f"{per:.2f} мс на вызов"
    return None, f"MBC: чтение 1 слова в простое — {cost} (часы сервера ПК, прошло чтений серии: {done})."


def cell(s: Session, setting: tuple[str, str, int, float | None], mbc: bool) -> dict[str, Any]:
    key, name, period, interval = setting
    s.link.write(C_PERIOD, period)
    s.link.write(C_MBC, 0)  # выкл и снова вкл: отказ прошлой клетки не тянется в эту
    s.sleep(0.2)
    bad_before = s.get(R_MBC + 4)
    s.link.write(C_MBC, int(mbc))
    s.sleep(0.3)
    asker = None if interval is None else Requester(s, interval)
    system = SysregReader(s) if key == "sysreg" else None
    pump = asker or system
    chains = []
    for _ in range(CHAINS):
        chains.append(chain(s, pump))
        if asker:
            asker.finish()
        if system:
            system.end_move("цепочка")
    samples = list(asker.samples) if asker else []
    sent, late, lost = (asker.sent, asker.late, asker.lost) if asker else (0, 0, 0)
    if system:
        system.compare_at_rest()
    stop = halt(s, pump)
    if asker:
        asker.finish()
    mbc_state = s.get(R_MBC) if mbc else None  # после всех ходов клетки
    bad = (s.get(R_MBC + 4) - bad_before) % 65536
    reads = sum(c["mbc_ok"] for c in chains)
    if system:
        system.end_move("ход +40 со стопом")
        system.compare_at_rest()
    s.link.write(C_PERIOD, 0)
    total = sum(c["ms"] for c in chains) / 1000

    def rate(*keys: str) -> float | None:
        return round(sum(c[k] for c in chains for k in keys) / total, 1) if total > 0 else None

    return {
        "mbc": mbc,
        "setting": key,
        "name": name,
        "chain_ms": _median([c["ms"] for c in chains]),
        "f2_per_s": rate("f2"),
        "poses_per_s": rate("pub", "answers"),
        "latency_ms": round(_median(samples)) if samples else None,
        "latency_max_ms": round(max(samples)) if samples else None,
        "latency_n": len(samples),
        "requests_sent": sent,
        "requests_late": late,
        "requests_lost": lost,
        "halt": stop,
        "mbc_per_s": rate("mbc_ok") if mbc else None,
        "mbc_bad": bad if mbc else None,
        "mbc_state": mbc_state,
        "mbc_worked": (reads > 0 and bad == 0) if mbc else None,
        "chains": chains,
        "sysreg": system.result() if system else None,
        "latency_samples_ms": [round(v, 1) for v in samples],
    }


# =====================  ОТЧЁТ  ================================================
def _show(value: Any) -> str:
    return NOT_MEASURED if value is None else str(value)


def table(cells: list[dict[str, Any]]) -> list[str]:
    head = (
        "| MBC | отдача позы | цепочка, мс | тактов f2/с | поз/с | запрос-ответ, мс: медиана / макс (n) "
        "| стоп: эхо, мс | стоп: путь после, мм | стоп: до покоя, мс, не больше | чтений MBC/с |"
    )
    lines = [head, "|" + "---|" * 10]
    for c in cells:
        latency = "-"
        if c["setting"] not in ("off", "sysreg"):
            latency = NOT_MEASURED
            if c["latency_n"]:
                latency = f"{c['latency_ms']} / {c['latency_max_ms']} ({c['latency_n']})"
            latency += f"; отправлено {c['requests_sent']}, после хода {c['requests_late']}"
            latency += f", без ответа {c['requests_lost']}"
        stop = c["halt"]
        path = stop["note"] or _show(stop["path_mm"])
        mbc = "-"
        if c["mbc"]:
            mbc = NOT_MEASURED if not c["mbc_per_s"] else str(c["mbc_per_s"])
            mbc += f", отказов {c['mbc_bad']}" if c["mbc_bad"] else ""
        used = "выкл"
        if c["mbc"]:
            used = "вкл" if c["mbc_worked"] else "вкл, MBC не работал"
        row = (
            used,
            c["name"],
            c["chain_ms"],
            _show(c["f2_per_s"]),
            _show(c["poses_per_s"]),
            latency,
            _show(stop["echo_ms"]),
            path,
            rest_text(stop["rest_upper_ms"], stop["step_ms"]),
            mbc,
        )
        lines.append("| " + " | ".join(str(v) for v in row) + " |")
    return lines


def sysreg_lines(cells: list[dict[str, Any]]) -> list[str]:
    """Что показали системные регистры. Чего не наблюдали — так и написано."""
    lines: list[str] = []
    for c in cells:
        got = c["sysreg"]
        if not got:
            continue
        lines.append(f"Системные регистры, MBC {'вкл' if c['mbc'] else 'выкл'} (только чтение):")
        if got["error"]:
            lines.append(f"- чтение не прошло: {got['error']}")
        if got["fc3_ms"] is not None:
            lines.append(f"- один FC3: медиана {got['fc3_ms']} мс, макс {got['fc3_max_ms']} мс")
        for number, move in enumerate(got["moves"], 1):
            changed = ", ".join(move["changed"]) or "ни одно значение"
            lines.append(
                f"- {move['kind']} №{number}: чтений {move['reads']}, разных X {move['distinct_x']} "
                f"(от {move['x_min']} до {move['x_max']}), смен X в секунду не меньше "
                f"{_show(move['changes_per_s'])} (читали {_show(move['reads_per_s'])} раз/с); "
                f"менялись: {changed}"
            )
        if not got["moves"]:
            lines.append(f"- меняются ли в движении: {NOT_MEASURED}")
        if got["rest"]:
            dx, dy = max(abs(r["dx_mm"]) for r in got["rest"]), max(abs(r["dy_mm"]) for r in got["rest"])
            lines.append(f"- в покое против позы пробы (шаг 0.1 мм): по X до {dx} мм, по Y до {dy} мм")
        else:
            lines.append(f"- расхождение с позой пробы в покое: {NOT_MEASURED}")
        base = next((o for o in cells if o["setting"] == "off" and o["mbc"] == c["mbc"]), None)
        if got["error"] or not any(move["kind"] == "цепочка" for move in got["moves"]):
            lines.append(f"- цепочка с чтением и без: {NOT_MEASURED}")
        elif base:
            lines.append(f"- цепочка с этим чтением {c['chain_ms']} мс, без чтения {base['chain_ms']} мс")
    return lines


NOTES = (
    "ЧИСЛА С VRC годятся только для отладки самой пробы: выводы о частоте позы, связи и системных регистрах "
    "— только после снятия на настоящем роботе.",
    "Строка «выкл» — опорный темп f2 в ходе: без геттеров позы и без TimerRead.",
    "Цепочка — медиана трёх: 20 точек по 2 мм, PASS, 10 %; время по таймеру робота до возврата MovL "
    "(тест 31 меряет с ПК и включает доставку команды).",
    "Стоп: путь — от позы, где робот увидел стоп, до покоя; путь, пройденный пока команда шла, не входит. "
    "«До покоя» — верхняя граница по часам ПК: рука встала не позже. Точность не лучше шага цикла ожидания "
    "на роботе (в скобках, мс), и в число входят геттеры и опрос ПК.",
    "«Смен X в секунду» не может быть больше темпа чтений ПК, поэтому это оценка снизу.",
    "Длительность ReadMBC во время хода не мерялась (нужен TimerRead в такте): виден только темп.",
    "Частоты 5/10/20 Гц задаёт ПК запросами; «каждый такт f2» отдаёт сам робот.",
    "Адреса системных регистров взяты из замера соседней сессии: на VRC проверен только X (один Jog в покое).",
    "На железе обмен идёт по Ethernet-кабелю и будет дольше: локальная петля VRC этого не показывает.",
)


def save_report(data: dict[str, Any], lines: list[str]) -> Path:
    folder = REPORTS / f"{time.strftime('%Y-%m-%d_%H%M%S')}_x{PROBE}"
    number = 1
    while folder.exists():
        number += 1
        folder = REPORTS / f"{time.strftime('%Y-%m-%d_%H%M%S')}_x{PROBE}_{number}"
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


# =====================  ПРОГОН  ===============================================
def _off_start(s: Session, start: list[float]) -> float | None:
    """Насколько рука от позы старта, мм: позу берём обычным запросом у f2. None — не читается."""
    s.req = s.req % 30000 + 1
    s.link.write(C_REQ, s.req)
    until = s.clock() + ANSWER_TIMEOUT_S
    while s.get(ANS) != s.req:
        if s.clock() > until:
            return None
        s.sleep(FAST_POLL_S)
    pose = [_s16(v) / 10 for v in s.link.read(POSE, 3)]
    return math.dist(pose, start[:3])


def _where(off: float | None) -> str:
    if off is None:
        return "Позу руки прочитать не удалось: проверьте, где она."
    return f"ВНИМАНИЕ: рука НЕ в старте: {off:.1f} мм." if off > AT_START_MM else "Рука в старте."


def _after_stop(s: Session, start: list[float]) -> str:
    """После прерванного прогона: дождаться конца программы, прочитать RETURN и позу."""
    try:
        until = s.clock() + END_WAIT_S
        while s.get(STATE) == 2 and s.clock() < until:
            s.sleep(POLL_S)
        if s.get(STATE) == 2:
            return f"Программа не закончила за {END_WAIT_S:.0f} с: проверьте, где рука."
        returned = s.get(0x160A)
        back = f"Возврат: {RETURNS.get(returned, 'не выполнялся')}. "
        return back + _where(_off_start(s, start))
    except (ReaderError, OSError) as failed:
        return f"Состояние после STOP прочитать не удалось ({failed}): проверьте, где рука."
    except KeyboardInterrupt:  # STOP уже записан: отчёт всё равно сохраняем
        return "Ожидание прервано вторым Ctrl+C: проверьте, где рука."


def _write_stop(link: Any) -> str:
    """Три попытки: после Ctrl+C посреди обмена первая может прочитать чужой ответ."""
    error: Exception | None = None
    for _ in range(3):
        try:
            cmd_stop(link)
            return "STOP записан."
        except (ReaderError, OSError) as failed:
            error = failed
    return f"STOP записать НЕ удалось: {error}."


def _confirm(s: Session, with_mbc: bool, ask: Callable[[str], str], out: Callable[[str], None]) -> list[float]:
    probe_id, state = s.link.read(BASE, 2)
    if probe_id == PROBE and state in (4, 5):
        why = s.ending()
        if Block(read_all(s.link)).u(0x1608) == 2:
            y = _s16(s.get(0x160D)) / 10
            edge = math.sqrt(max(590**2 - (abs(y) + 50) ** 2, 0)) - 50
            why += f". При Y = {y:.1f} нужно 0 ≤ X ≤ {edge:.1f} мм"
        raise ReaderError(f"программа не ждёт GO: {why}. Исправьте и перезапустите программу")
    _ready(s.link, PROBE)
    first = s.get(0x1603)
    s.sleep(0.5)
    if s.get(0x1603) == first:
        raise ReaderError("GO не записан: heartbeat не растёт — программа не запущена")
    start = [_s16(v) / 10 for v in s.link.read(0x160C, 4)]
    out(f"Проба x8. Только Virtual Robot ({HOST}:{PORT}). Поза на старте программы, X/Y/Z/RZ:")
    out("  " + " / ".join(f"{v:.1f}" for v in start))
    out(f"  Робот ездит только по X: от {start[0]:.1f} до {start[0] + FAR_OFF_MM:.1f} мм, 10 %. Y, Z, RZ не меняются.")
    out(f"  Клеток: {len(SETTINGS) * (2 if with_mbc else 1)}; в каждой 3 цепочки PASS и ход +40 мм со стопом посреди.")
    out(f"  Ожидаемое время прогона: {EXPECTED_TIME}.")
    out("  Проба сама включит серво (RobotServoOn) и в конце его не выключит.")
    out("  Стоп: Ctrl+C здесь, команда stop из другого окна или кнопка Stop в DRAStudio.")
    try:
        answer = ask("Наберите yes, чтобы проба включила серво и робот поехал: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        raise ReaderError("отменено: нужно набрать yes. Ничего не записано")
    _ready(s.link, PROBE)  # пока человек думал, всё могло измениться
    return start


def run(
    link: Any,
    server: Any | None,
    *,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.perf_counter,  # у monotonic на Windows шаг 15.6 мс
) -> tuple[Path, bool]:
    """Вся матрица. Отчёт пишется и для прерванного прогона. Возврат: папка, дошёл ли до конца."""
    s = Session(link, sleep, clock)
    start = _confirm(s, server is not None, ask, out)
    for addr in (C_PERIOD, C_REQ, C_MBC, C_HALT, C_KIND, C_SEQ):
        link.write(addr, 0)
    cells: list[dict[str, Any]] = []
    summary: list[str] = []
    data: dict[str, Any] = {"probe": PROBE, "start_pose": start, "cells": cells}
    done = False
    reason = "непредвиденная ошибка клиента"
    try:
        link.write(GO, 1)  # GO — последним
        deadline = clock() + 15
        while s.get(STATE) != 2:
            if s.get(STATE) in (3, 4, 5) or clock() > deadline:
                raise ReaderError(f"проба не начала работу после GO: {s.ending()}")
            sleep(POLL_S)
        data["idle_costs"] = c = costs(s)
        summary.append(
            f"Цены в простое: 4 геттера позы {c['getters_ms']} мс ({c['getters_n']} раз); запись позы "
            f"(5 WriteModbus) {c['writes_ms']} мс ({c['writes_n']} раз); TimerRead {c['timer_read_ms']} мс "
            f"({c['timer_n']} раз)."
        )
        why = "сервер MBC не запущен (--no-mbc)"
        if server is not None:
            why, line = mbc_check(s, server)
        else:
            line = f"MBC: клетки пропущены — {why}."
        out(line)
        summary.append(line)
        data["mbc_skipped"] = why
        plan = [(setting, mbc) for mbc in ((False, True) if why is None else (False,)) for setting in SETTINGS]
        for number, (setting, mbc) in enumerate(plan, 1):
            cells.append(cell(s, setting, mbc))
            out(f"  клетка {number}/{len(plan)}: MBC {'вкл' if mbc else 'выкл'}, {setting[1]} — готова")
        link.write(C_MBC, 0)
        s.command(CMD_END)
        s.seq = 0
        deadline = clock() + COMMAND_TIMEOUT_S
        while s.get(STATE) == 2:
            if clock() > deadline:
                raise ReaderError(f"проба не закончила после команды «конец». {SERVO_WARNING}")
            sleep(POLL_S)
        if s.get(STATE) != 3:
            raise ReaderError(f"проба закончила неудачно: {s.ending()}")
        returned = s.get(0x160A)
        off = _off_start(s, start)
        if returned not in (1, 5) or off is None or off > AT_START_MM:
            raise ReaderError(f"конец прогона: {RETURNS.get(returned, returned)}. {_where(off)}")
        summary.append(f"Конец: {RETURNS[returned]}. Серво осталось включённым.")
        done = True
    except KeyboardInterrupt:
        reason = "прервано Ctrl+C"
    except (ReaderError, OSError) as exc:
        reason = str(exc)
    finally:
        if not done:  # любой незаконченный прогон: STOP и предупреждение о серво
            reason = f"{reason.rstrip('.')}. {_write_stop(link)}"
            if SERVO_WARNING not in reason:
                reason += f" {SERVO_WARNING}"
            out(f"ПРОГОН ПРЕРВАН: {reason}")
            reason += f" {_after_stop(s, start)}"
            summary.insert(0, f"ПРОГОН ПРЕРВАН: {reason}")
            data["aborted"] = reason
    lines = ["# Проба x8 «баланс» (с движением, VRC)", "", *summary, "", *table(cells), ""]
    lines += [*sysreg_lines(cells), "", *NOTES]
    data["completed"] = done
    folder = save_report(data, lines)
    out("\n".join(lines))
    out(f"отчёт: {folder}")
    return folder, done


# =====================  CLI  ==================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Проба x8. Только {HOST}:{PORT}, unit {UNIT}; сервер MBC — {MBC_HOST}:{MBC_PORT}.",
        allow_abbrev=False,
    )
    parser.add_argument("cmd", choices=("run", "stop"), help="run — вся матрица; stop — записать STOP")
    parser.add_argument("--host", default=HOST, help="разрешён только 127.0.0.1")
    parser.add_argument("--no-mbc", action="store_true", help="без сервера и без клеток MBC")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    link = server = None
    try:
        check_host(args.host)
        if args.cmd == "run" and not args.no_mbc:
            server = MbcServer(MBC_PORT)
        link = ModbusLink()
        if args.cmd == "stop":
            cmd_stop(link)
            print("STOP записан (0x1607 = 1).")
            return 0
        _, done = run(link, server)
        return 0 if done else 1
    except ReaderError as exc:
        print(f"ОТКАЗ: {exc}", file=sys.stderr)
        return 1
    finally:
        if link is not None:
            link.close()
        if server is not None:
            server.close()


if __name__ == "__main__":
    raise SystemExit(main())
