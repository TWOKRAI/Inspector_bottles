"""
ПК-сторона проб VRC.2a (x1, x2, x3). Только симулятор на этой машине: адрес — 127.0.0.1.

    python extra_read.py go x1 [--n 1000]        # записать входы и GO
    python extra_read.py go x2
    python extra_read.py read x1                 # разобрать блок 0x1600, сохранить отчёт
    python extra_read.py socket [--port-base 5300]   # x3: сам даёт GO и работает TCP-клиентом

Отчёты: ``robot/pc_platform_probe/reports/<дата>_<время>_x<N>/`` (report.json, report.md).
Зависимости: pymodbus==3.15.0.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

# Адрес не настраивается нарочно: эти пробы гоняются только на VRC этой машины.
HOST = "127.0.0.1"
PORT = 504
UNIT = 2

BASE, SIZE, CHUNK = 0x1600, 0x100, 60
PROBE_ID, STATE, STEP, HEARTBEAT, GO = 0x1600, 0x1601, 0x1602, 0x1603, 0x1604
IN1, IN2, IN3 = 0x1605, 0x1606, 0x1607
REQ_SEQ, REQ_ACTION = 0x1608, 0x1609
REPORTS = Path(__file__).resolve().parent.parent / "reports"

STATES = {
    0: "не готова (x2: идёт окно простоя)",
    1: "ждёт GO",
    2: "идёт",
    3: "готово",
    4: "отказ: на платформе нет нужной функции",
    5: "ошибка",
}
SIGN = {0: "не дошли", 1: "число >= 0", 2: "число < 0", 3: "ошибка вызова", 4: "nil", 5: "не число"}
MEASURE = {0: "не дошли", 1: "замерено", 2: "вызов бросил ошибку", 3: "нет функции или таймера", 4: "странный итог"}
CALL = {0: "не пробовали", 1: "ок", 2: "ошибка", 3: "вернул nil", 4: "не измерено"}
ORDER = {0: "ни один", 1: "синтаксис (spacing, delimiter, cmd)", 2: "пример (spacing, cmd, delimiter)"}
KIND = {
    0: "не дошли",
    1: "строка",
    2: "таблица",
    3: "nil",
    4: "пустая строка",
    5: "ошибка",
    6: "другое",
    7: "не измерено",
}
STATUS = {0: "не дошли", 1: "Connected", 2: "DisConnected", 3: "другое", 5: "ошибка", 7: "не измерено"}
PCSTAT = {0: "не спрашивали", 1: "ок", 2: "не вышло", 3: "данных нет", 4: "второго клиента не приняли"}
LINE_END = {
    0: "не дошли",
    1: "принята вся",
    2: "платформа перестала отдавать данные",
    3: "предел вызовов пробы (это не предел платформы)",
    4: "пришли чужие байты",
    5: "не измерено: в буфере остаток прошлой строки",
    6: "не измерено: действие ПК не вышло",
}

OPS = (
    "empty",
    "read",
    "write",
    "mread30",
    "mread60",
    "mread120",
    "mwrite30",
    "mwrite60",
    "mwrite120",
    "print",
)
LINES = (64, 256, 1024, 4096)
# у каждой длины свой байт: x3_socket.lua сверяет первый байт каждой части
LINE_BYTES = {64: b"C", 256: b"D", 1024: b"E", 4096: b"F"}
N_MAX, PORT_BASE_MIN, PORT_BASE_MAX = 20000, 3000, 9990
# таймеру верим, если после DELAY(0.2) он показал около 200 мс, а замер не короче 10 мс
TIMER_CAL_MS, MIN_MEDIAN_MS = (150, 300), 10


class ReaderError(RuntimeError):
    """Понятная пользователю причина отказа."""


# =====================  РАСКЛАДКА БЛОКА (копия шапок .lua)  ===================
# Поле: (имя, адрес, тип, расшифровка кодов). Тип: u — 0..65535, s — знаковое, i32 — [lo, hi].
Field = tuple[str, int, str, dict[int, str] | None]

COMMON: list[Field] = [
    ("probe_id", PROBE_ID, "u", None),
    ("state", STATE, "u", STATES),
    ("step", STEP, "u", None),
    ("heartbeat", HEARTBEAT, "u", None),
    ("go", GO, "u", None),
    ("in1", IN1, "u", None),
    ("in2", IN2, "u", None),
    ("in3", IN3, "u", None),
]


def _x1_fields() -> list[Field]:
    out: list[Field] = [
        ("s9_a_value", 0x1608, "i32", None),
        ("s9_b_value", 0x160A, "i32", None),
        ("s9_a_code", 0x160C, "u", SIGN),
        ("s9_b_code", 0x160D, "u", SIGN),
    ]
    # обратное направление: Lua писала -1, -32768, 32767, 32768, 65535
    out += [(f"s9_back_{i}", 0x1610 + i, "u", None) for i in range(5)]
    out += [(f"s9_back_{i}_code", 0x1615 + i, "u", CALL) for i in range(5)]
    out += [
        ("timer_cal_ms", 0x161A, "i32", None),
        ("n_fast", 0x161D, "u", None),
        ("n_multi", 0x161E, "u", None),
        ("n_print", 0x161F, "u", None),
    ]
    for i, op in enumerate(OPS):
        row = 0x1620 + 8 * i
        out.append((f"{op}_code", row, "u", MEASURE))
        out += [(f"{op}_ms{s}", row + 1 + 2 * (s - 1), "i32", None) for s in (1, 2, 3)]
        out.append((f"{op}_extra", row + 7, "s", None))
    return out


def _x2_fields() -> list[Field]:
    names = (
        ("c1", 0x1608),
        ("c2", 0x160A),
        ("c3", 0x160C),
        ("idle_ms", 0x160E),
        ("idle_c1", 0x1610),
        ("idle_c2", 0x1612),
        ("idle_c3", 0x1614),
        ("at_err_c1", 0x1618),
        ("at_err_c2", 0x161A),
        ("at_err_c3", 0x161C),
        ("after_c1", 0x161E),
        ("after_c2", 0x1620),
        ("after_c3", 0x1622),
        ("after_ms", 0x1624),
    )
    out: list[Field] = [(name, addr, "i32", None) for name, addr in names]
    out += [
        ("err_raised", 0x1616, "u", None),
        ("err_kind", 0x1617, "u", {0: "нет", 1: "error()", 2: "поле nil"}),
        ("verdict", 0x1626, "u", {0: "нет итога", 1: "f1 пережила ошибку", 2: "f2 после GO не вызывалась"}),
        ("local_seen_by_f2", 0x1627, "u", {0: "f2 не вызывалась", 5: "старое значение", 123: "local общая"}),
    ]
    return out


def _x3_fields() -> list[Field]:
    out: list[Field] = [
        ("req_seq", 0x1608, "u", None),
        ("req_action", 0x1609, "u", None),
        ("req_port", 0x160A, "u", None),
        ("req_arg", 0x160B, "u", None),
        ("order_used", 0x160C, "u", ORDER),
        ("try_syntax", 0x160D, "u", CALL),
        ("try_example", 0x160E, "u", CALL),
        ("port_base", 0x160F, "u", None),
        ("f2_ticks", 0x1610, "i32", None),
        ("control_ticks", 0x1612, "i32", None),
        ("control_ms", 0x1614, "i32", None),
        ("send_code", 0x1616, "u", CALL),
        ("send_ms", 0x1617, "i32", None),
        ("send_pc_status", 0x1619, "u", PCSTAT),
    ]
    for i in range(4):
        row = 0x1620 + 17 * i
        out += [(f"rx{i}_server", row, "u", CALL), (f"rx{i}_timeout_ms", row + 1, "u", None)]
        for k in range(3):
            at = row + 2 + 5 * k
            out += [
                (f"rx{i}_call{k}_ms", at, "i32", None),
                (f"rx{i}_call{k}_ticks", at + 2, "i32", None),
                (f"rx{i}_call{k}_kind", at + 4, "u", KIND),
            ]
    for j, size in enumerate(LINES):
        row = 0x1668 + 7 * j
        out += [
            (f"line{size}_sent", row, "u", None),
            (f"line{size}_first_kind", row + 1, "u", KIND),
            (f"line{size}_first_len", row + 2, "u", None),
            (f"line{size}_len", row + 3, "u", None),
            (f"line{size}_calls", row + 4, "u", None),
            (f"line{size}_ms", row + 5, "i32", None),
        ]
    for k in range(3):
        out += [
            (f"two_read{k}_kind", 0x1688 + 3 * k, "u", KIND),
            (f"two_read{k}_first", 0x1689 + 3 * k, "u", None),
            (f"two_read{k}_len", 0x168A + 3 * k, "u", None),
        ]
    out += [
        ("two_send", 0x1691, "u", CALL),
        ("two_status", 0x1692, "u", STATUS),
        ("two_status_err", 0x1693, "s", None),
        ("two_allstatus", 0x1694, "u", CALL),
        ("two_allstatus_ports", 0x1695, "s", None),
        ("two_pc_status", 0x1696, "u", PCSTAT),
        ("dis_status_before", 0x1698, "u", STATUS),
        ("dis_recv_kind", 0x1699, "u", KIND),
        ("dis_recv_ms", 0x169A, "i32", None),
        ("dis_send", 0x169C, "u", CALL),
        ("dis_send_ms", 0x169D, "i32", None),
        ("dis_status_after", 0x169F, "u", STATUS),
        ("reco_kind", 0x16A0, "u", KIND),
        ("reco_len", 0x16A1, "u", None),
        ("reco_pc_status", 0x16A2, "u", PCSTAT),
        ("noclient_server", 0x16A8, "u", CALL),
        ("noclient_kind", 0x16A9, "u", KIND),
        ("noclient_ms", 0x16AA, "i32", None),
        ("noclient_ticks", 0x16AC, "i32", None),
        ("err_step", 0x16E0, "u", None),
        ("fail_code", 0x16E1, "u", {0: "нет", 1: "ПК не ответил на запрос", 2: "ошибка программы"}),
    ]
    return out


def _x3_extra_fields() -> list[Field]:
    """Статусы ПК и признаки «не измерено»."""
    out: list[Field] = [
        ("reco_first", 0x16AE, "u", None),
        ("idle_kind", 0x16A3, "u", KIND),
        ("idle_len", 0x16A4, "u", None),
        ("idle_first", 0x16A5, "u", None),
        ("send_read_pc", 0x16B0, "u", PCSTAT),
        ("main_port", 0x16F6, "u", None),
        ("two_connect_pc", 0x16FD, "u", PCSTAT),
        ("two_drain_clean", 0x16FE, "u", None),
        ("two_read_pc", 0x16FF, "u", PCSTAT),
    ]
    for j, size in enumerate(LINES):
        at = 0x16E2 + 4 * j
        out += [
            (f"line{size}_pc", at, "u", PCSTAT),
            (f"line{size}_end", at + 1, "u", LINE_END),
            (f"line{size}_drained", at + 2, "u", None),
            (f"line{size}_clean", at + 3, "u", None),
        ]
    out += [(f"rx{i}_pc", 0x16F2 + i, "u", PCSTAT) for i in range(4)]
    for k, name in enumerate(("base", "base1", "base5")):
        out += [(f"{name}_syntax", 0x16F7 + 2 * k, "u", CALL), (f"{name}_example", 0x16F8 + 2 * k, "u", CALL)]
    return out


LAYOUT: dict[int, list[Field]] = {1: _x1_fields(), 2: _x2_fields(), 3: _x3_fields() + _x3_extra_fields()}


def decode(probe: int, regs: list[int]) -> dict[str, Any]:
    """Именованные поля из блока регистров 0x1600..0x16FF (256 слов, 0..65535)."""

    def word(addr: int) -> int:
        return regs[addr - BASE] & 0xFFFF

    out: dict[str, Any] = {}
    for name, addr, kind, _legend in COMMON + LAYOUT[probe]:
        value = word(addr)
        if kind == "s" and value >= 0x8000:
            value -= 0x10000
        elif kind == "i32":
            value |= word(addr + 1) << 16
            if value >= 0x80000000:
                value -= 0x100000000
        out[name] = value

    def text(start: int, count: int) -> str:
        raw = b"".join(word(start + i).to_bytes(2, "big") for i in range(count))
        return raw.rstrip(b"\0").decode("utf-8", errors="replace")

    out["err_text"] = text(0x16C0, 32)
    if probe == 3:
        out["create_err_text"] = text(0x16B1, 15)
    return out


def summary(probe: int, f: dict[str, Any], heartbeat_grows: bool | None = None) -> list[str]:
    """Выводы, которые считаются из полей. Чего не измерено — так и сказано."""
    lines = [f"Состояние: {STATES.get(f['state'], f['state'])}, STEP {f['step']}."]
    if probe == 1:
        return lines + _summary_x1(f)
    if probe == 2:
        return lines + _summary_x2(f, heartbeat_grows)
    return lines + _summary_x3(f)


def _summary_x1(f: dict[str, Any]) -> list[str]:
    low, high = TIMER_CAL_MS
    if not low <= f["timer_cal_ms"] <= high:
        return [f"Цена вызовов не измерено: после DELAY(0.2) таймер показал {f['timer_cal_ms']} мс."]
    lines = []
    empty = sorted(f[f"empty_ms{s}"] for s in (1, 2, 3))[1]
    for op in OPS[1:]:
        n = f["n_print"] if op == "print" else f["n_multi"] if op.startswith("m") else f["n_fast"]
        median = sorted(f[f"{op}_ms{s}"] for s in (1, 2, 3))[1]
        if f[f"{op}_code"] not in (1, 4) or median < 0 or empty < 0 or not n or not f["n_fast"]:
            lines.append(f"{op}: не измерено ({MEASURE.get(f[f'{op}_code'], '?')}).")
            continue
        if median < MIN_MEDIAN_MS:
            lines.append(f"{op}: не измерено, медиана {median} мс ниже разрешения таймера (повтори с большим --n).")
            continue
        difference = median - empty * n / f["n_fast"]
        if difference <= 0:
            lines.append(f"{op}: не измерено, не дороже пустого цикла (медиана {median} мс).")
            continue
        mark = "" if f[f"{op}_code"] == 1 else " (итог вызова странный, см. extra)"
        lines.append(f"{op}: {difference / n:.4f} мс на вызов (медиана {median} мс, n={n}, минус пустой цикл){mark}.")
    return lines


def _summary_x2(f: dict[str, Any], heartbeat_grows: bool | None) -> list[str]:
    lines = []
    if f["idle_ms"] > 0:
        rate = {k: f[f"idle_{k}"] * 1000 / f["idle_ms"] for k in ("c1", "c2", "c3")}
        lines.append(f"Простой, тиков в секунду: f1 {rate['c1']:.1f}, f2 {rate['c2']:.1f}, f3 {rate['c3']:.1f}.")
    if f["state"] == 2 and heartbeat_grows:
        lines.append("Проба ещё идёт (heartbeat растёт): повтори read x2.")
    elif f["state"] == 2 and heartbeat_grows is False:
        lines.append("Heartbeat не растёт: проект стоит. Итога после ошибки программа не записала.")
    elif f["state"] == 3 and f["err_raised"]:
        for k, task in (("c1", "f1"), ("c2", "f2"), ("c3", "f3")):
            alive = "тикает" if f[f"after_{k}"] > 0 else "НЕ тикает"
            lines.append(f"После ошибки {task} {alive} (прирост {f[f'after_{k}']}).")
        if heartbeat_grows is False:
            lines.append("Окно после ошибки пройдено, но сейчас heartbeat не растёт: программа уже не работает.")
    return lines


def _summary_x3(f: dict[str, Any]) -> list[str]:
    tried = any(f[f"{port}_{order}"] for port in ("base", "base1", "base5") for order in ("syntax", "example"))
    if f["order_used"]:
        lines = [f"Порядок аргументов: {ORDER.get(f['order_used'], '?')}, порт {f['main_port']}."]
    elif f["state"] == 3 and tried:  # все попытки сделаны и вернулись
        lines = ["Порядок аргументов: ни один, сервер не создан."]
    else:
        lines = ["Порядок аргументов: не дошли."]
    for i in range(4):
        if f[f"rx{i}_pc"] not in (0, 1):
            lines.append(f"Receive, таймаут {f[f'rx{i}_timeout_ms']} мс: не измерено, ПК не подключился.")
    for size in LINES:
        end = f[f"line{size}_end"]
        if end:
            got = f"принято {f[f'line{size}_len']}, вызовов {f[f'line{size}_calls']}, " if end < 5 else ""
            lines.append(f"Строка {size}: {got}{LINE_END.get(end, end)}.")
    asked = f["two_connect_pc"]
    if asked and (asked != 1 or not f["two_drain_clean"] or f["two_pc_status"] == 2):
        lines.append("Два клиента: не измерено (ПК не смог или в буфере остаток).")
    elif f["two_pc_status"] == 4:
        lines.append("Два клиента: второго не приняли.")
    return lines


# =====================  СВЯЗЬ  ================================================
class ModbusLink:
    def __init__(self) -> None:
        self.client = ModbusTcpClient(HOST, port=PORT, timeout=2)
        if not self.client.connect():
            raise ReaderError(f"нет соединения с {HOST}:{PORT} (запущена ли VRC?)")

    def read(self, addr: int, count: int = 1) -> list[int]:
        try:
            reply = self.client.read_holding_registers(addr, count=count, device_id=UNIT)
        except (ModbusException, OSError) as exc:
            raise ReaderError(f"чтение 0x{addr:04X}×{count}: {exc}") from exc
        if reply.isError():
            raise ReaderError(f"чтение 0x{addr:04X}×{count}: {reply}")
        return list(reply.registers)

    def write(self, addr: int, value: int) -> None:
        try:
            reply = self.client.write_register(addr, value & 0xFFFF, device_id=UNIT)
        except (ModbusException, OSError) as exc:
            raise ReaderError(f"запись 0x{addr:04X}: {exc}") from exc
        if reply.isError():
            raise ReaderError(f"запись 0x{addr:04X}: {reply}")

    def close(self) -> None:
        self.client.close()


def read_block(link: Any) -> list[int]:
    regs: list[int] = []
    for offset in range(0, SIZE, CHUNK):
        regs += link.read(BASE + offset, min(CHUNK, SIZE - offset))
    return regs


def tcp_connect(port: int) -> socket.socket:
    if not 3000 <= port <= 10000:
        raise ReaderError(f"порт {port} вне 3000..10000")
    return socket.create_connection((HOST, port), timeout=3)


class SocketDriver:
    """TCP-клиент для x3: выполняет запросы программы, всё увиденное пишет в ``log``."""

    def __init__(
        self,
        link: Any,
        connect: Callable[[int], Any] = tcp_connect,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        retry_s: float = 20.0,
    ) -> None:
        self.clock = clock
        self.retry_s = retry_s  # меньше тех 30 с, что программа ждёт ответа
        self.pending: dict[str, Any] | None = None
        self.link = link
        self.connect = connect
        self.sleep = sleep
        self.clients: list[Any] = []
        self.log: list[dict[str, Any]] = []
        self.seen = 0

    def close(self) -> None:
        for client in self.clients:
            client.close()
        self.clients = []

    def step(self) -> bool:
        """Выполнить новый запрос, если он есть. True — запрос подтверждён.

        Действие 7 не блокирует: по одной попытке подключения за вызов, пока программа не
        создаст сервер (``SocketServer`` может сам ждать клиента).
        """
        seq = self.link.read(REQ_SEQ, 1)[0]
        if seq == 0 or seq == self.seen:
            return False
        if self.pending is None or self.pending["entry"]["seq"] != seq:
            action, port, arg = self.link.read(REQ_ACTION, 3)  # номер записан последним
            entry: dict[str, Any] = {"seq": seq, "action": action, "port": port, "arg": arg}
            self.pending = None
            if action != 7:
                try:
                    status = self._perform(action, port, arg, entry)
                except (OSError, ReaderError) as exc:
                    entry["error"] = f"{type(exc).__name__}: {exc}"
                    status = 2
                return self._ack(entry, status)
            self.close()
            self.pending = {"entry": entry, "since": self.clock()}
        entry = self.pending["entry"]
        entry["attempts"] = entry.get("attempts", 0) + 1
        try:
            self._open(entry["port"])
        except (OSError, ReaderError) as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            if self.clock() - self.pending["since"] < self.retry_s:
                return False
            return self._ack(entry, 2)
        entry.pop("error", None)
        return self._ack(entry, 1)

    def _ack(self, entry: dict[str, Any], status: int) -> bool:
        entry["status"] = status
        self.log.append(entry)
        self.link.write(IN2, status)
        self.link.write(IN1, entry["seq"])  # подтверждение — последним
        self.seen = entry["seq"]
        self.pending = None
        return True

    def _open(self, port: int) -> Any:
        client = self.connect(port)
        self.clients.append(client)
        return client

    def _first(self) -> Any:
        if not self.clients:
            raise ReaderError("нет подключённого клиента")
        return self.clients[0]

    def _perform(self, action: int, port: int, arg: int, entry: dict[str, Any]) -> int:
        if action == 1:
            self.close()
            self._open(port)
        elif action == 2:
            got = False
            for index, client in enumerate(self.clients):
                data = self._drain(client, entry)
                got = got or bool(data)
                self.log.append({"client": index, "data": repr(data)})
            return 1 if got else 3
        elif action == 3:
            self._first().sendall(LINE_BYTES.get(arg, b"Z") * arg + b"\r\n")
        elif action == 4:
            # сначала первый клиент: отказ второму не должен отменить замер
            self._first().sendall(b"AAAA\r\n")
            self.sleep(0.2)
            try:
                self._open(port).sendall(b"BBBB\r\n")
            except OSError as exc:  # это уже ответ платформы, а не сбой замера
                entry["error"] = f"{type(exc).__name__}: {exc}"
                return 4
        elif action == 5:
            self.close()
        elif action == 6:
            self.close()
            self._open(port).sendall(b"RECO\r\n")
        else:
            entry["error"] = "неизвестное действие"
            return 2
        return 1 if action == 5 or self.clients else 2

    def _drain(self, client: Any, entry: dict[str, Any]) -> bytes:
        data = b""
        client.settimeout(0.5)
        try:
            while len(data) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    entry["closed_by_robot"] = True
                    break
                data += chunk
        except TimeoutError:
            pass
        except OSError as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        return data


# =====================  КОМАНДЫ  ==============================================
def _heartbeat_grows(link: Any, sleep: Callable[[float], None], pause: float) -> bool:
    first = link.read(HEARTBEAT, 1)[0]
    sleep(pause)
    return link.read(HEARTBEAT, 1)[0] != first


def cmd_go(
    link: Any, probe: int, *, n: int = 0, port_base: int = 0, sleep: Callable[[float], None] = time.sleep
) -> None:
    if not (n == 0 or 1 <= n <= N_MAX):
        raise ReaderError(f"--n {n}: допустимо 1..{N_MAX} (0 — по умолчанию)")
    if not (port_base == 0 or PORT_BASE_MIN <= port_base <= PORT_BASE_MAX):
        raise ReaderError(f"--port-base {port_base}: допустимо {PORT_BASE_MIN}..{PORT_BASE_MAX}")
    probe_id, state = link.read(PROBE_ID, 2)
    if probe_id != probe:
        raise ReaderError(f"в контроллере программа с PROBE_ID={probe_id}, нужна x{probe}")
    if state == 0 and probe == 2:
        raise ReaderError("GO не записан: идёт окно простоя. Подожди несколько секунд и повтори go x2")
    if state != 1:
        raise ReaderError(f"GO не записан: состояние {state} ({STATES.get(state, '?')}). Перезапусти программу")
    if not _heartbeat_grows(link, sleep, 0.5):
        raise ReaderError("GO не записан: heartbeat не растёт — программа не запущена")
    if probe == 1:
        link.write(IN1, 32768)
        link.write(IN2, 65535)
        link.write(IN3, n)
    elif probe == 3:
        link.write(IN3, port_base)
    link.write(GO, 1)  # GO — после входов


def save_report(probe: int, regs: list[int], extra: dict[str, Any]) -> Path:
    fields = decode(probe, regs)
    folder = REPORTS / f"{time.strftime('%Y-%m-%d_%H%M%S')}_x{probe}"
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "probe": probe,
        "fields": fields,
        "summary": summary(probe, fields, extra.get("heartbeat_grows")),
        "raw": regs,
        **extra,
    }
    (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    legends = {name: legend for name, _a, _k, legend in COMMON + LAYOUT[probe] if legend}
    md = [f"# Проба x{probe}", "", *data["summary"], ""]
    md += [f"{key}: {value}" for key, value in extra.items() if key != "pc_log"]
    md += ["", "| поле | значение | расшифровка |", "|---|---|---|"]
    md += [f"| {name} | {value} | {legends.get(name, {}).get(value, '')} |" for name, value in fields.items()]
    if extra.get("pc_log"):
        md += ["", "## Что видел клиент ПК", "", "```"]
        md += [json.dumps(entry, ensure_ascii=False)[:300] for entry in extra["pc_log"]]
        md += ["```"]
    (folder / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return folder


def cmd_read(link: Any, probe: int, *, sleep: Callable[[float], None] = time.sleep) -> Path:
    grows = _heartbeat_grows(link, sleep, 1.0)
    regs = read_block(link)
    extra: dict[str, Any] = {"heartbeat_grows": grows}
    if regs[0] != probe:
        extra["warning"] = f"PROBE_ID={regs[0]}, а читали как x{probe}: поля недостоверны"
    return save_report(probe, regs, extra)


def cmd_socket(
    link: Any,
    *,
    port_base: int = 0,
    stall_s: float = 30.0,
    connect: Callable[[int], Any] = tcp_connect,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Path:
    probe_id, state = link.read(PROBE_ID, 2)
    if probe_id != 3:
        raise ReaderError(f"в контроллере программа с PROBE_ID={probe_id}, нужна x3")
    if state == 1:
        cmd_go(link, 3, port_base=port_base, sleep=sleep)
    elif state != 2:
        raise ReaderError(f"состояние {state} ({STATES.get(state, '?')}). Перезапусти программу x3")
    driver = SocketDriver(link, connect=connect, sleep=sleep, clock=clock)
    extra: dict[str, Any] = {}
    regs = [0] * SIZE  # последний прочитанный блок: связь с симулятором может оборваться
    block_at, last, since = None, None, clock()
    try:
        while True:
            driver.step()
            state, step, beat = link.read(STATE, 3)
            if (state, step, driver.seen) != block_at:
                regs = read_block(link)
                block_at = (state, step, driver.seen)
            if state in (3, 4, 5):
                break
            now = (step, beat, driver.seen)
            if now != last:
                last, since = now, clock()
            elif clock() - since > stall_s:
                extra["stalled"] = f"{stall_s:.0f} с без изменений: STEP {step} — вызов не вернулся или проект стоит"
                break
            sleep(0.02)
    except (ReaderError, OSError) as exc:
        extra["aborted"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        driver.close()
        extra["pc_log"] = driver.log
        # отчёт пишется и при обрыве: то, что уже измерено, не теряется
        try:
            regs = read_block(link)
        except (ReaderError, OSError) as exc:
            extra["stale_block"] = f"блок не перечитан ({exc}); поля — из последнего удачного чтения"
        folder = save_report(3, regs, extra)
        print(f"отчёт: {folder}")
    return folder


# =====================  CLI  ==================================================
def _probe_number(text: str) -> int:
    number = text.lower().removeprefix("x")
    if number not in ("1", "2", "3"):
        raise argparse.ArgumentTypeError("проба: x1, x2 или x3")
    return int(number)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"Пробы VRC.2a. Только {HOST}:{PORT}, unit {UNIT}.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    read = sub.add_parser("read", help="разобрать блок результата и сохранить отчёт")
    read.add_argument("probe", type=_probe_number)
    go = sub.add_parser("go", help="записать входы и GO")
    go.add_argument("probe", type=_probe_number)
    go.add_argument("--n", type=int, default=0, help="x1: число повторов быстрых вызовов (0 = 1000)")
    go.add_argument("--port-base", type=int, default=0, help="x3: первый TCP-порт (0 = 5300)")
    sock = sub.add_parser("socket", help="x3: GO и TCP-клиент")
    sock.add_argument("--port-base", type=int, default=0, help="первый TCP-порт (0 = 5300)")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # консоль Windows не UTF-8, а в тексте ошибки бывает U+FFFD
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    link = None
    try:
        link = ModbusLink()
        if args.cmd == "go":
            cmd_go(link, args.probe, n=args.n, port_base=args.port_base)
            print(f"GO записан для x{args.probe}")
        elif args.cmd == "read":
            folder = cmd_read(link, args.probe)
            print((folder / "report.md").read_text(encoding="utf-8"))
            print(f"отчёт: {folder}")
        else:
            folder = cmd_socket(link, port_base=args.port_base)
            print((folder / "report.md").read_text(encoding="utf-8"))
    except ReaderError as exc:
        print(f"ОТКАЗ: {exc}", file=sys.stderr)
        return 1
    finally:
        if link is not None:
            link.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
