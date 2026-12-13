"""y5: ищет позу робота в регистрах Virtual Robot. Только чтение (FC3), только 127.0.0.1.

    snap <имя>                  снять регистры 0x0000..0xFFFF три раза подряд
    diff <было> <стало>         показать изменившиеся регистры
    diff a b --delta 20         пометить пары, у которых изменение похоже на 20 мм (градусов)
    watch                       опрашивать позу, пока руку двигают; частота обновления

Порядок: snap a, затем сдвинуть руку Jog-ом по одной оси, затем snap b и diff a b.
"""

import argparse
import json
import math
import socket
import struct
import sys
import time
from pathlib import Path

HOST = "127.0.0.1"  # настоящий робот этой пробой не читается
UNIT = 2
BLOCK = 100
PASSES = 3
DEFAULT_DIR = Path(__file__).resolve().parents[1] / "reports" / "y5_pose"


class Reader:
    def __init__(self, port):
        self.sock = socket.create_connection((HOST, port), timeout=3.0)
        self.tid = 0

    def _recv(self, n):
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("сервер закрыл соединение")
            data += chunk
        return data

    def read(self, addr, count):
        """Список слов или None, если сервер ответил исключением Modbus."""
        self.tid = (self.tid + 1) & 0xFFFF
        self.sock.sendall(struct.pack(">HHHBBHH", self.tid, 0, 6, UNIT, 3, addr, count))
        tid, _, length, _ = struct.unpack(">HHHB", self._recv(7))
        pdu = self._recv(length - 1)
        if tid != self.tid:
            raise ConnectionError(f"чужой ответ: ждали {self.tid}, пришёл {tid}")
        if pdu[0] & 0x80:
            return None
        return list(struct.unpack(f">{count}H", pdu[2 : 2 + count * 2]))


def scan(reader, start, count, out):
    """Читает блок; на исключении делит пополам, чтобы не потерять читаемые соседи."""
    try:
        words = reader.read(start, count)
    except OSError as exc:
        raise SystemExit(f"Связь оборвалась на адресе 0x{start:04X} ({count} слов): {exc}") from exc
    if words is not None:
        out.update(zip(range(start, start + count), words))
    elif count > 1:
        half = count // 2
        scan(reader, start, half, out)
        scan(reader, start + half, count - half, out)


def take_snapshot(port, pause=0.5):
    reader = Reader(port)
    passes = []
    for i in range(PASSES):
        if i:
            time.sleep(pause)
        values = {}
        for start in range(0, 0x10000, BLOCK):
            scan(reader, start, min(BLOCK, 0x10000 - start), values)
        passes.append(values)
    reader.sock.close()
    first = passes[0]
    noisy = sorted(a for a in first if any(p.get(a) != first[a] for p in passes[1:]))
    return {"readable": len(first), "noisy": noisy, "values": {str(a): v for a, v in passes[-1].items()}}


def signed(value, bits):
    return value - (1 << bits) if value >= (1 << (bits - 1)) else value


def pair_view(old, new):
    """old, new — пары слов (младшее первым). Возврат: (dw_old, dw_new, f_old, f_new)."""
    dw = [signed(w[0] | (w[1] << 16), 32) for w in (old, new)]
    fl = [struct.unpack("<f", struct.pack("<HH", *w))[0] for w in (old, new)]
    return dw[0], dw[1], fl[0], fl[1]


def looks_like(delta, dw_diff, f_diff):
    if delta is None:
        return ""
    want = abs(delta)
    for scale in (1000, 100, 10, 1):
        if abs(abs(dw_diff) - want * scale) <= max(1, want * scale * 0.02):
            return f"  <-- DW, единица 1/{scale}"
    if abs(abs(f_diff) - want) <= want * 0.02:
        return "  <-- float"
    return ""


def diff_snapshots(a, b, delta=None):
    va = {int(k): v for k, v in a["values"].items()}
    vb = {int(k): v for k, v in b["values"].items()}
    noisy = set(a["noisy"]) | set(b["noisy"])
    changed = sorted(x for x in va.keys() & vb.keys() if va[x] != vb[x] and x not in noisy)
    lines = [f"изменилось слов: {len(changed)}; шумных (меняются без движения) отброшено: {len(noisy)}"]
    for base in sorted({x & ~1 for x in changed}):
        old = (va.get(base, 0), va.get(base + 1, 0))
        new = (vb.get(base, 0), vb.get(base + 1, 0))
        dw0, dw1, f0, f1 = pair_view(old, new)
        lines.append(
            f"0x{base:04X}  W {old[0]},{old[1]} -> {new[0]},{new[1]}  "
            f"DW {dw0} -> {dw1} ({dw1 - dw0:+d})  F {f0:.6g} -> {f1:.6g}"
            f"{looks_like(delta, dw1 - dw0, f1 - f0)}"
        )
    return lines


def read_pose(reader):
    """(X, Y, Z, RZ, J1, J2, J3, J4) в тысячных долях мм и градуса."""
    cart, joints = reader.read(0x00F0, 12), reader.read(0x0168, 8)
    if cart is None or joints is None:
        raise SystemExit("регистры позы не читаются")
    c = struct.unpack("<6i", struct.pack("<12H", *cart))
    return (c[0], c[1], c[2], c[5], *struct.unpack("<4i", struct.pack("<8H", *joints)))


def watch(port, limit, quiet, period):
    """Опрашивает позу. Кончает через quiet с тишины после движения или через limit с."""
    reader = Reader(port)
    start = time.perf_counter()
    rows = [(0.0, read_pose(reader))]  # только моменты изменения
    reads = 1
    while True:
        time.sleep(period)
        pose = read_pose(reader)
        now = time.perf_counter() - start
        reads += 1
        if pose != rows[-1][1]:
            rows.append((now, pose))
        if now >= limit or (len(rows) > 1 and now - rows[-1][0] >= quiet):
            break
    reader.sock.close()
    return {"seconds": now, "reads": reads, "rows": rows}


def watch_report(result, gap=0.5):
    rows = result["rows"]
    lines = [
        f"опрос: {result['reads']} чтений позы за {result['seconds']:.1f} с "
        f"({result['reads'] / result['seconds']:.0f} в секунду); изменений позы: {len(rows) - 1}"
    ]
    # первое изменение сравнивать не с чем; паузы длиннее gap — рука стояла
    pairs = [(b[0] - a[0], a[1], b[1]) for a, b in zip(rows[1:], rows[2:]) if b[0] - a[0] < gap]
    if not pairs:
        lines.append("движения не было или оно слишком короткое")
        return lines
    steps = sorted(p[0] * 1000 for p in pairs)
    xyz = max(max(abs(n[i] - o[i]) for i in range(3)) for _, o, n in pairs) / 1000
    lines.append(
        f"интервал между обновлениями в движении, мс: медиана {steps[len(steps) // 2]:.1f}, "
        f"p95 {steps[math.ceil(len(steps) * 0.95) - 1]:.1f}, макс {steps[-1]:.1f} (по {len(steps)})"
    )
    lines.append(f"наибольший скачок X/Y/Z между соседними обновлениями: {xyz:.3f} мм")
    return lines


def main():
    parser = argparse.ArgumentParser(description="y5: поиск позы в регистрах VRC (только чтение)")
    parser.add_argument("--port", type=int, default=504)
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("snap").add_argument("name")
    d = sub.add_parser("diff")
    d.add_argument("old")
    d.add_argument("new")
    d.add_argument("--delta", type=float, help="на сколько мм или градусов сдвинули ось")
    w = sub.add_parser("watch")
    w.add_argument("--limit", type=float, default=90.0, help="не дольше, с")
    w.add_argument("--quiet", type=float, default=10.0, help="тишина после движения, с")
    w.add_argument("--period", type=float, default=0.002, help="пауза между опросами, с")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    if args.cmd == "watch":
        result = watch(args.port, args.limit, args.quiet, args.period)
        args.dir.mkdir(parents=True, exist_ok=True)
        path = args.dir / f"watch_{time.strftime('%H%M%S')}.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        print("\n".join(watch_report(result)))
        print(f"-> {path}")
    elif args.cmd == "snap":
        t0 = time.perf_counter()
        snap = take_snapshot(args.port)
        args.dir.mkdir(parents=True, exist_ok=True)
        path = args.dir / f"{args.name}.json"
        path.write_text(json.dumps(snap), encoding="utf-8")
        nonzero = sum(1 for v in snap["values"].values() if v)
        print(
            f"читаемых регистров {snap['readable']}, ненулевых {nonzero}, шумных {len(snap['noisy'])}, "
            f"{time.perf_counter() - t0:.1f} с -> {path}"
        )
    else:
        old, new = (json.loads((args.dir / f"{n}.json").read_text(encoding="utf-8")) for n in (args.old, args.new))
        print("\n".join(diff_snapshots(old, new, args.delta)))


if __name__ == "__main__":
    main()
