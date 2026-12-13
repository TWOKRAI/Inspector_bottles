"""y3: Modbus TCP-сервер на ПК, который меряет, как часто к нему ходит VRC.

Пара к y3_mbc_rate.lua. Слушает только 127.0.0.1:5031, понимает FC3, FC6, FC16.
Время считается здесь (perf_counter): у TimerRead на VRC шаг около 15 мс.

Особые адреса:
  0x1F00  номер фазы (пишет программа); 99 — конец, сервер пишет отчёт и выходит
  0x1F10  чтение отвечает с задержкой 1.5 с (проверка таймаута)
  0x1F11  после ответа на запись сервер сам рвёт соединение (как перезапуск симулятора)
Остальные регистры отдают значение, равное своему адресу, пока их не записали.

Запуск: python y3_server.py [предельное_время_с] [папка_отчётов] [порт]
Для y4_cost.lua порт 5032: на 5031 может слушать сервер соседней пробы.
"""

import asyncio
import json
import math
import statistics
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

HOST, PORT = "127.0.0.1", 5031
PHASE_REG, SLOW_REG, DROP_REG = 0x1F00, 0x1F10, 0x1F11
SLOW_S = 1.5
END = 99
PHASES = {
    1: "запись позы, 4 значения DW",
    2: "чтение позиции ленты, 1 значение DW",
    3: "полный цикл: поза -> запись -> чтение ленты",
    4: "порядок слов и знак DW",
    5: "сервер отвечает с задержкой 1.5 с",
    6: "сервер рвёт соединение",
    7: "подключение к порту, где никого нет",
    8: "пауза 3 с, затем 6 с",
}
# В этих фазах важен каждый кадр; в сериях печать исказила бы замер.
VERBOSE = {4, 5, 6, 8}

registers: dict[int, int] = {}
times: dict[int, list[float]] = {}
frames: dict[int, list[str]] = {}
events: list[str] = []
phase = 0
started = time.perf_counter()
done: asyncio.Event


def note(text: str) -> None:
    line = f"{time.perf_counter() - started:9.3f} с  фаза {phase}  {text}"
    events.append(line)
    print(line, flush=True)


def stats(stamps: list[float]) -> dict:
    """Частота и интервалы между запросами одной фазы."""
    if len(stamps) < 2:
        return {"requests": len(stamps)}
    gaps = sorted((b - a) * 1000 for a, b in zip(stamps, stamps[1:]))
    total = stamps[-1] - stamps[0]
    return {
        "requests": len(stamps),
        "per_second": round((len(stamps) - 1) / total, 1),
        "gap_ms_median": round(statistics.median(gaps), 3),
        "gap_ms_p95": round(gaps[math.ceil(len(gaps) * 0.95) - 1], 3),
        "gap_ms_max": round(gaps[-1], 3),
    }


def answer(pdu: bytes) -> bytes:
    fc = pdu[0]
    if fc == 3:
        addr, count = struct.unpack(">HH", pdu[1:5])
        values = [registers.get(addr + i, addr + i) for i in range(count)]
        return struct.pack(f">BB{count}H", fc, count * 2, *values)
    if fc == 6:
        addr, value = struct.unpack(">HH", pdu[1:5])
        registers[addr] = value
        return pdu[:5]
    if fc == 16:
        addr, count = struct.unpack(">HH", pdu[1:5])
        for i, value in enumerate(struct.unpack(f">{count}H", pdu[6 : 6 + count * 2])):
            registers[addr + i] = value
        return pdu[:5]
    return bytes([fc | 0x80, 1])  # функция не поддерживается


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    global phase
    peer = writer.get_extra_info("peername")
    note(f"подключение {peer}")
    try:
        while True:
            head = await reader.readexactly(7)
            stamp = time.perf_counter()
            tid, proto, length, unit = struct.unpack(">HHHB", head)
            pdu = await reader.readexactly(length - 1)
            addr = struct.unpack(">H", pdu[1:3])[0] if len(pdu) >= 3 else None
            reply = answer(pdu)
            marker = addr == PHASE_REG and pdu[0] in (6, 16)
            if marker:
                if phase in times:
                    print(f"фаза {phase}: {stats(times[phase])}", flush=True)
                phase = registers[PHASE_REG]
                note(f"начало: {PHASES.get(phase, 'конец' if phase == END else '?')}")
            else:
                times.setdefault(phase, []).append(stamp)
                if phase in VERBOSE:
                    frames.setdefault(phase, []).append(pdu.hex(" "))
                    note(f"tid={tid} unit={unit} запрос={pdu.hex(' ')}")
            if addr == SLOW_REG and pdu[0] == 3:
                await asyncio.sleep(SLOW_S)
                note(f"отдаю задержанный ответ tid={tid}")
            writer.write(struct.pack(">HHHB", tid, proto, len(reply) + 1, unit) + reply)
            await writer.drain()
            if addr == DROP_REG and pdu[0] in (6, 16):
                note("рву соединение")
                break
            if marker and phase == END:
                done.set()
    except (asyncio.IncompleteReadError, ConnectionError):
        note(f"клиент отключился {peer}")
    finally:
        writer.close()


def write_report(out_root: Path) -> None:
    if not times:
        print("запросов не было, отчёт не пишу", flush=True)
        return
    out = out_root / f"{datetime.now():%Y-%m-%d_%H%M%S}_y3"
    out.mkdir(parents=True)
    data = {
        "completed": phase == END,
        "phases": {str(n): {"name": PHASES.get(n, "?"), **stats(s)} for n, s in times.items()},
        "frames": {str(n): f for n, f in frames.items()},
        "events": events,
    }
    (out / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [
        "# y3: обмен VRC -> сервер на ПК",
        "",
        f"Программа дошла до конца: {'да' if data['completed'] else 'нет'}.",
        "",
        "| Фаза | Что | Запросов | В секунду | Интервал, мс: медиана / p95 / макс |",
        "|---|---|---|---|---|",
    ]
    for n, p in data["phases"].items():
        gaps = " / ".join(str(p.get(k, "-")) for k in ("gap_ms_median", "gap_ms_p95", "gap_ms_max"))
        lines.append(f"| {n} | {p['name']} | {p['requests']} | {p.get('per_second', '-')} | {gaps} |")
    lines += ["", "В фазе 3 на один цикл два запроса.", "", "## События", "", "```", *events, "```", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"отчёт: {out}", flush=True)


async def main(limit_s: float, out_root: Path) -> None:
    global done
    done = asyncio.Event()
    server = await asyncio.start_server(handle, HOST, PORT)
    print(f"слушаю {HOST}:{PORT}, не дольше {limit_s:.0f} с", flush=True)
    try:
        await asyncio.wait_for(done.wait(), limit_s)
        await asyncio.sleep(1)
    except TimeoutError:
        print("предельное время вышло", flush=True)
    finally:
        server.close()
        write_report(out_root)


if __name__ == "__main__":
    limit = float(sys.argv[1]) if len(sys.argv) > 1 else 3600.0
    root = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent.parent / "reports"
    PORT = int(sys.argv[3]) if len(sys.argv) > 3 else PORT
    asyncio.run(main(limit, root))
