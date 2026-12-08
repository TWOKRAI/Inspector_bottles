"""Следит за регистрами Virtual Robot, пока работает проба f3. Только чтение (FC3).

Purpose: найти регистры, которые меняются при включении серво. Читает 0x0000..0x1FFF по кругу и
пишет в JSONL каждое изменение со временем. Адрес — только ``127.0.0.1`` (проверка в read_block).

    python robot/pc_platform_probe/fable/f3_watch.py --seconds 240 --log <файл.jsonl>
    python robot/pc_platform_probe/fable/f3_watch.py --report <файл.jsonl>
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from f1_read import ModbusError, read_block

HOST, PORT, UNIT = "127.0.0.1", 504, 2
END = 0x2000
BLOCK = 125
MANY = 12  # столько изменений отчёт печатает целиком; больше — начало, конец и пометка


def sweep(skip: set[int], errors: list[tuple[int, str]], first: bool) -> dict[int, int]:
    """Один круг чтения. Блок, отвергнутый на ПЕРВОМ круге, дальше не читается; поздний сбой
    пишется в errors, а блок читается и дальше."""
    values: dict[int, int] = {}
    for base in range(0, END, BLOCK):
        if base in skip:
            continue
        try:
            words = read_block(HOST, PORT, UNIT, base, min(BLOCK, END - base))
        except (ModbusError, OSError) as exc:
            if first and isinstance(exc, ModbusError):
                skip.add(base)
            elif first:
                raise
            else:
                errors.append((base, str(exc)))
            continue
        values.update(enumerate(words, base))
    return values


def watch(seconds: float, log: Path) -> int:
    skip: set[int] = set()
    errors: list[tuple[int, str]] = []
    start = time.monotonic()
    last = sweep(skip, errors, True)
    if not last:
        print("ни один блок не читается: наблюдать нечего")
        return 1
    changed: set[int] = set()
    sweeps, failures = 1, 0
    with log.open("x", encoding="utf-8") as out:  # «x»: прошлую запись не затираем
        head = {"start": time.strftime("%H:%M:%S"), "registers": len(last), "skipped_blocks": sorted(skip)}
        out.write(json.dumps(head) + "\n")
        out.flush()
        try:
            while time.monotonic() - start < seconds:
                errors.clear()
                now = sweep(skip, errors, False)
                t = round(time.monotonic() - start, 2)
                sweeps += 1
                for base, text in errors:
                    failures += 1
                    out.write(json.dumps({"t": t, "base": base, "error": text}) + "\n")
                for address, value in now.items():
                    if address in last and value != last[address]:
                        changed.add(address)
                        out.write(json.dumps({"t": t, "a": address, "old": last[address], "new": value}) + "\n")
                out.flush()
                last.update(now)  # пропущенный блок хранит прошлое значение: изменение не теряется
                time.sleep(0.2)
        finally:
            spent = round(time.monotonic() - start, 1)
            out.write(json.dumps({"sweeps": sweeps, "seconds": spent, "failed_reads": failures}) + "\n")
    print(f"кругов {sweeps}, регистров {len(last)}, пропущено блоков {len(skip)}, "
          f"сбоев чтения {failures}, менялись {len(changed)}")
    return 0


def report(log: Path) -> int:
    """История каждого изменившегося регистра одной строкой."""
    history: dict[int, list[str]] = {}
    finished = False
    for line in log.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if "a" not in row:
            finished = finished or "sweeps" in row
            print(line[:600])
            continue
        history.setdefault(row["a"], [str(row["old"])]).append(f"{row['new']}@{row['t']}")
    for address, steps in sorted(history.items()):
        count = len(steps) - 1
        if count <= MANY:
            print(f"0x{address:04X}: " + " -> ".join(steps))
        else:
            print(f"0x{address:04X}: {count} изменений (частый): " + " -> ".join(steps[:5])
                  + " ... " + " -> ".join(steps[-4:]))
    print(f"изменившихся регистров: {len(history)}")
    if not finished:
        print("ВНИМАНИЕ: итоговой строки нет — наблюдение оборвалось или ещё идёт")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Изменения регистров Virtual Robot (только чтение)")
    parser.add_argument("--seconds", type=float, default=240.0)
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.report is not None:
        return report(args.report)
    if args.log is None:
        parser.error("нужен --log или --report")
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
