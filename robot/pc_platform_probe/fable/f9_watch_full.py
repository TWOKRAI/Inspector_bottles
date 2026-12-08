"""Следит за всеми регистрами 0x0000..0xFFFF Virtual Robot одним соединением. Только чтение (FC3).

Формат журнала тот же, что у ``f3_watch.py``. Адрес — только 127.0.0.1:504, unit 2.

    python robot/pc_platform_probe/fable/f9_watch_full.py --seconds 290 --log <файл.jsonl>
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import time
from pathlib import Path

HOST, PORT, UNIT = "127.0.0.1", 504, 2
BLOCK = 64  # кусок в 125 задевает границы областей и отвергается целиком


def recv(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise OSError("соединение закрыто")
        data += part
    return data


def sweep(sock: socket.socket) -> tuple[dict[int, int], list[tuple[int, str]]]:
    """Один круг. Отказ блока (исключение Modbus) пишется в список, обрыв связи — исключение."""
    values: dict[int, int] = {}
    errors: list[tuple[int, str]] = []
    for tid, base in enumerate(range(0, 0x10000, BLOCK), 1):
        sock.sendall(struct.pack(">HHHBBHH", tid, 0, 6, UNIT, 3, base, BLOCK))  # только FC3
        got_tid, _, length, _ = struct.unpack(">HHHB", recv(sock, 7))
        pdu = recv(sock, length - 1)
        if got_tid != tid:
            raise OSError(f"чужой ответ: ждали {tid}, пришёл {got_tid}")
        if pdu[0] & 0x80:
            errors.append((base, f"исключение {pdu[1]}"))
            continue
        values.update(enumerate(struct.unpack(f">{(len(pdu) - 2) // 2}H", pdu[2:]), base))
    return values, errors


def watch(seconds: float, log: Path) -> int:
    with socket.create_connection((HOST, PORT), timeout=3) as sock, log.open("x", encoding="utf-8") as out:
        start = time.monotonic()
        last, errors = sweep(sock)
        head = {"start": time.strftime("%H:%M:%S"), "registers": len(last), "skipped_blocks": [b for b, _ in errors]}
        out.write(json.dumps(head) + "\n")
        out.flush()
        sweeps, failures = 1, 0
        try:
            while time.monotonic() - start < seconds:
                now, errors = sweep(sock)
                t = round(time.monotonic() - start, 2)
                sweeps += 1
                for base, text in errors:
                    failures += 1
                    out.write(json.dumps({"t": t, "base": base, "error": text}) + "\n")
                for address, value in now.items():
                    if address in last and value != last[address]:
                        out.write(json.dumps({"t": t, "a": address, "old": last[address], "new": value}) + "\n")
                out.flush()
                last.update(now)
                time.sleep(0.1)
        finally:
            spent = round(time.monotonic() - start, 1)
            out.write(json.dumps({"sweeps": sweeps, "seconds": spent, "failed_reads": failures}) + "\n")
    print(f"кругов {sweeps}, регистров {len(last)}, секунд {spent}, сбоев чтения {failures}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Изменения всех регистров Virtual Robot (только чтение)")
    parser.add_argument("--seconds", type=float, default=290.0)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return watch(args.seconds, args.log)
    except FileExistsError:
        print(f"Лог уже есть, не затираю: {args.log}")
        return 1
    except OSError as exc:
        print(f"Нет ответа от {HOST}:{PORT}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
