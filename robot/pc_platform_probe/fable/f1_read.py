"""Читатель итогов пробы f1 (f1_sysreg.lua). Только чтение, только Virtual Robot.

Purpose: прочитать блок 0x1780..0x17BF по Modbus TCP (FC3) и напечатать ответы на вопросы Q1–Q5.

Клиент ничего не пишет: в модуле нет ни FC6, ни FC16. Адрес — только ``127.0.0.1`` (Virtual Robot
слушает порт 504, unit 2); любой другой хост отклоняется до открытия сокета. Зависимостей нет:
кадр Modbus TCP собирается из ``struct``.

Запуск из корня репозитория (через гейт, класс ``light``)::

    PYTHONUTF8=1 bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" \
        light <сессия> python robot/pc_platform_probe/fable/f1_read.py
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import struct
import sys
from pathlib import Path

__all__ = ["BASE", "COUNT", "HostForbidden", "ModbusError", "decode", "main", "read_block", "verdicts"]

BASE = 0x1780
COUNT = 64
ALLOWED_HOST = "127.0.0.1"
FC_READ_HOLDING = 3
PROBE_ID = 241
TICK_MS = 15.6  # шаг таймера VRC: разрешение длительности серии
SAT16 = 32767  # предел слова со знаком: дальше проба обрезает
MATCH_TOL = 0.05  # допуск совпадения с геттерами, мм и градусы
Q4_LIMIT = "Проверены только вызов и координаты X, Y, Z, RZ: рука точки обратно не читается."
BENT_REACH_MM = 599.0  # плечи 300 + 300: ближе этого к оси рука считается согнутой
API_NAMES = (
    "registerErrorHandleFile",
    "MArchL",
    "MArchP",
    "MovLR",
    "OpenWorkSpace",
    "WorkSpace",
    "SafetyStatus",
    "GetUF",
    "ConnectMBC",
    "SocketServer",
    "AuxTasksAdd",
    "ContinueCartesianJOG",
)


class HostForbidden(ValueError):
    """Хост не Virtual Robot на этой машине."""


class ModbusError(RuntimeError):
    """Сервер ответил исключением или кадр не разобран."""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ModbusError(f"соединение закрыто: получено {len(data)} из {n} байт")
        data += chunk
    return data


def read_block(host: str, port: int, unit: int, address: int, count: int, timeout: float = 1.0) -> list[int]:
    """Одно чтение FC3. Возвращает слова 0..65535. Других функций Modbus в модуле нет."""
    if host != ALLOWED_HOST:
        raise HostForbidden(f"разрешён только {ALLOWED_HOST}, получен {host!r}")
    if not 1 <= count <= 125:
        raise ValueError(f"count вне 1..125: {count}")
    request = struct.pack(">HHHBBHH", 1, 0, 6, unit, FC_READ_HOLDING, address, count)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request)
        _tid, _pid, length, _unit = struct.unpack(">HHHB", _recv_exact(sock, 7))
        body = _recv_exact(sock, length - 1)
    if not body:
        raise ModbusError("пустой ответ")
    if body[0] == FC_READ_HOLDING | 0x80:
        raise ModbusError(f"исключение Modbus, код {body[1] if len(body) > 1 else '?'}")
    if body[0] != FC_READ_HOLDING or len(body) != 2 + 2 * count or body[1] != 2 * count:
        raise ModbusError(f"неожиданный ответ: fc={body[0]}, длина {len(body)}")
    return list(struct.unpack(f">{count}H", body[2:]))


def _s16(word: int) -> int:
    return word - 65536 if word >= 32768 else word


def decode(words: list[int]) -> dict:
    """Блок итогов -> словарь. Чистая функция: сети не касается."""
    if len(words) != COUNT:
        raise ValueError(f"нужно {COUNT} слов, получено {len(words)}")
    s = [_s16(w) for w in words]
    q1 = s[3]
    return {
        "probe_id": s[0],
        "state": s[1],
        "step": s[2],
        "sys_block_w": bool(q1 & 1),
        "sys_single_dw": bool(q1 & 2),
        "sys_single_w": bool(q1 & 4),
        "sys_zero": bool(q1 & 8),
        "sys_pose": [v / 10 for v in s[4:8]],
        "getter_pose": [v / 10 for v in s[8:12]],
        "diff": [v / 1000 for v in s[12:16]],
        "joints_ok": s[16] == 1,
        "joints": [v / 10 for v in s[17:21]],
        "fk_error_mm": s[21] / 1000,
        "n_sys": s[22] * 1000,  # в регистре тысячи: 50000 не влезает в слово со знаком
        "ms_sys": s[23],
        "n_get": s[24],
        "ms_get": s[25],
        "hand": s[26],
        "anchor_hand0": s[27] == 1,
        "anchor_hand1": s[28] == 1,
        "anchor_readback0": bool(s[29] & 1),
        "anchor_readback1": bool(s[29] & 2),
        "api": {name: bool(s[30] & (1 << i)) for i, name in enumerate(API_NAMES)},
        "getters_ok": s[31] == 1,
        "run": s[32],
        "anchor_x0": s[33],
        "anchor_x1": s[34],
    }


def _bounded(value: float) -> str:
    """Разница или ошибка в мм: на пределе слова известна только нижняя граница."""
    return "> 32.767" if abs(value) >= SAT16 / 1000 else f"{value:.3f}"


def _per_read(ms: int, n: int) -> str:
    """Мс на одно чтение с разрешением, которое даёт шаг таймера на всю серию."""
    resolution = TICK_MS / n
    digits = max(0, -math.floor(math.log10(resolution)))
    if ms >= SAT16:
        return f"> {SAT16 / n:.{digits}f} (счётчик серии насыщен на {SAT16} мс)"
    if ms <= TICK_MS + 1:  # один тик: известна только верхняя граница
        return f"< {(ms + TICK_MS) / n:.{digits}f} (серия не длиннее шага таймера)"
    return f"{ms / n:.{digits}f} ± {resolution:.{digits}f}"


def _run_line(d: dict) -> str:
    if d["state"] != 3 and d["step"] < 20:  # поза и рука пишутся на шаге 10: нули — ещё не ответ
        return f"Прогон №{d['run']}: поза не снята."
    if d["getters_ok"]:
        x, y, z, rz = d["getter_pose"]
        pose = f"поза X={x:.1f} Y={y:.1f} Z={z:.1f} RZ={rz:.1f}"
    else:
        pose = "поза геттерами не получена"
    return f"Прогон №{d['run']}: {pose}, RobotHand={d['hand']}."


def _q2(d: dict) -> list[str]:
    if not d["getters_ok"]:
        return ["Q2: геттеры позу не отдали, сравнить не с чем."]
    out = []
    compared, skipped = [], []
    for name, getter, diff in zip(("X", "Y", "Z", "RZ"), d["getter_pose"], d["diff"]):
        # ноль против нуля не доказательство: непрочитанный регистр даёт то же самое
        if name in ("Z", "RZ") and getter == 0 and abs(diff) <= MATCH_TOL:
            skipped.append(name)
        else:
            compared.append((name, abs(diff)))
    names = ", ".join(name for name, _ in compared)
    worst = max(value for _, value in compared)
    if worst <= MATCH_TOL:
        out.append(f"Q2: в покое совпадают с геттерами по {names} (наибольшая разница {worst:.3f}).")
    else:
        out.append(f"Q2: НЕ совпадают с геттерами: наибольшая разница {_bounded(worst)} — адреса или формат другие.")
    if skipped:
        out.append(f"Q2: сравнение {', '.join(skipped)} не отвечено: значение 0, сдвинь ось от нуля и повтори.")
    if d["joints_ok"]:
        if math.hypot(d["getter_pose"][0], d["getter_pose"][1]) < BENT_REACH_MM:
            fk = _bounded(d["fk_error_mm"])
            out.append(f"Q2: прямая задача по J1, J2 (плечи 300+300) расходится с X, Y на {fk} мм.")
        else:
            out.append("Q2: проверка суставов не отвечена: рука не согнута, нужен прогон с согнутой рукой.")
    return out


def _q4(d: dict) -> str:
    points = (
        (0, 88, "anchor_hand0", "anchor_readback0", "anchor_x0"),
        (1, 89, "anchor_hand1", "anchor_readback1", "anchor_x1"),
    )
    if d["hand"] != -1:
        readback = ", ".join(
            f"точка {point} — {'совпало' if d[confirmed] else 'НЕ совпало'}"
            for _hand, point, _call, confirmed, _x in points
        )
        return (
            f"Q4: этим прогоном НЕ отвечен: RobotHand={d['hand']}, а нужна вытянутая рука (-1). "
            f"Обратное чтение: {readback}. {Q4_LIMIT}"
        )
    parts = []
    for hand, _point, call, confirmed, x in points:
        if not d[call]:
            state = "ОТКАЗ"
        elif d[confirmed]:
            state = f"принята (обратное чтение X={d[x]} совпало)"
        else:
            state = f"НЕ принята: вызов прошёл, но обратное чтение не равно записанному X={d[x]}"
        parts.append(f"точка с рукой {hand} — {state}")
    return f"Q4: RobotHand=-1; {', '.join(parts)}. {Q4_LIMIT}"


def _q1_q2(d: dict) -> list[str]:
    if d["sys_block_w"]:
        return ["Q1: программа робота ЧИТАЕТ системные регистры позы блоком."]
    if d["sys_zero"]:
        return ["Q1: программа робота НЕ читает системные регистры блоком: пришли одни нули."]
    return ["Q1: программа робота НЕ читает системные регистры блоком."]


def _q3(d: dict) -> str:
    if d["n_sys"] <= 0:
        return "Q3: цена не снята (нет серии регистров)."
    sys_part = f"поза из регистров {_per_read(d['ms_sys'], d['n_sys'])} мс за чтение (серия {d['n_sys']})"
    if d["n_get"] <= 0:
        return f"Q3: {sys_part}; серия геттеров не снята."
    get_part = f"четыре геттера {_per_read(d['ms_get'], d['n_get'])} мс"
    return f"Q3: {sys_part}, {get_part} (шаг таймера {TICK_MS} мс, один прогон)."


def _q5(d: dict) -> str:
    missing = [name for name, present in d["api"].items() if not present]
    listed = ", ".join(missing) if missing else "все из списка есть"
    return f"Q5: нет функций: {listed}. Наличие имени не значит, что функция работает."


def verdicts(d: dict) -> list[str]:
    """Ответы на Q1–Q5 простыми словами. Чистая функция.

    Незаконченный прогон: печатается только то, что проба успела записать. Что успела, видно по
    номеру шага: регистры шагов, до которых она не дошла, нулевые и ответом не являются.
    """
    if d["probe_id"] != PROBE_ID:
        return [f"В регистрах не проба f1 (ID={d['probe_id']}, нужен {PROBE_ID}): в main.lua другая программа."]
    finished = d["state"] == 3
    step = 99 if finished else d["step"]
    out = [_run_line(d)]
    if not finished:
        out.append(
            f"Проба не дошла до конца: состояние {d['state']}, шаг {d['step']}. Ниже только то, что успело "
            "записаться. Смотри консоль DRAStudio."
        )
    if step >= 30:
        out.extend(_q1_q2(d))
    else:
        out.append("Q1: не снято, прогон оборвался раньше.")
    if step >= 40 and d["sys_block_w"]:
        out.extend(_q2(d))
    out.append(_q3(d))
    out.append(_q4(d) if finished else "Q4: не отвечен: прогон не закончен.")
    out.append(_q5(d) if step >= 70 else "Q5: не снято, прогон оборвался раньше.")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Итоги пробы f1 (только чтение, только Virtual Robot)")
    parser.add_argument("--host", default=ALLOWED_HOST)
    parser.add_argument("--port", type=int, default=504)
    parser.add_argument("--unit", type=int, default=2)
    parser.add_argument("--save", type=Path, default=None, help="куда записать JSON (по умолчанию не пишется)")
    args = parser.parse_args(argv)
    try:
        words = read_block(args.host, args.port, args.unit, BASE, COUNT)
    except HostForbidden as exc:
        print(f"Отказ: {exc}")
        return 2
    except (OSError, ModbusError) as exc:
        print(f"Нет ответа от {args.host}:{args.port}: {exc}")
        return 1
    result = decode(words)
    for line in verdicts(result):
        print(line)
    if args.save is not None:
        args.save.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Сохранено: {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
