"""Замер 1.6: цена вердикта ``sync`` на ``documents.db`` под горячими ``queued``-журналами.

Плечи, нагрузка, часы, оракул и правила негодного прогона — ``contract-v1.md`` плана
``plans/2026-11-27_journal-unified-service``, «Дополнения поправки 69»; плечо ``purge-lock`` —
``tasks/1.6.md`` (поправка 73). Пороги назначены лидом и здесь не подбираются. Запуск — README.md.

Журнал настоящий: ``make_journal_sink`` на секции ``observability.documents`` из ``system.yaml``,
подменяются только ``db_path``. Каждый писатель — отдельный процесс (``spawn``).
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import multiprocessing as mp
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # только своё дерево: пакет не editable, чужая копия не должна подмешаться

import yaml  # noqa: E402

import Services.journal  # noqa: E402
from Services.journal.policy import publish_policy  # noqa: E402
from Services.journal.wiring import make_journal_sink  # noqa: E402

SYSTEM_YAML = ROOT / "multiprocess_prototype" / "backend" / "config" / "system.yaml"

DURATION_SEC = 33.0
WARMUP_SEC = 3.0
RATE_FLOOR = 0.95  # доля номинальной частоты; ниже — прогон негоден
VERDICT_RATE = 20.0
HOT_RATES = (50.0, 50.0, 50.0, 50.0, 50.0, 50.0, 200.0)
STORM_RATE = 1000.0
QUIET_SPREAD_LIMIT_MS = 10.0
VERDICT_P99_MS = 20.0
VERDICT_MAX_MS = 200.0
RECORD_P99_MS = 0.2
PURGE_LOCK_SEC = 2.0
PURGE_RECORDS = 1000
START_WAIT_SEC = 90.0

ARMS = ("quiet", "load", "same-file", "storm", "purge-lock")
# Порядок прогонов внутри повтора; по повторам сдвигается по кругу. quiet — дважды (A/A).
RUNS = ("quiet-A", "load", "same-file", "storm-a", "storm-b", "quiet-B", "purge-lock")


# -- конфиг -----------------------------------------------------------------


def load_section() -> dict:
    with SYSTEM_YAML.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)["observability"]["documents"]


def run_section(run_dir: Path, *, same_file: bool) -> dict:
    """Секция приложения; меняются только ``db_path``. ``same_file`` — горячее хранилище в ``documents.db``."""
    section = copy.deepcopy(load_section())
    storages = section["config"]["storages"]
    documents = str(run_dir / "documents.db")
    storages["main"]["config"]["db_path"] = documents
    storages["hot"]["config"]["db_path"] = documents if same_file else str(run_dir / "journal_hot.db")
    return section


def db_paths(section: dict) -> dict[str, str]:
    return {name: spec["config"]["db_path"] for name, spec in section["config"]["storages"].items()}


# -- писатель (дочерний процесс) --------------------------------------------


def _hold_lock(db_path: str, seconds: float, taken: threading.Event) -> None:
    """Чужой ``BEGIN IMMEDIATE`` своим соединением; держит файл ``seconds``."""
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        taken.set()
        time.sleep(seconds)
        conn.execute("ROLLBACK")
    finally:
        taken.set()
        conn.close()


def _storm_ctx(command: str) -> dict:
    return {"command": command, "refused_by": "bench_gate", "sender": "bench", "data": {}}


def _writer(spec: dict, ready: Any, start: Any) -> None:
    """Один процесс — один ``Journal`` и один темп. Итог — JSON в ``spec["out"]``."""
    result: dict[str, Any] = {"name": spec["name"], "role": spec["role"], "rate": spec["rate"]}
    try:
        journal = make_journal_sink(spec["section"]["config"])
        journal.bind_process(spec["name"])
        result["module_file"] = Services.journal.__file__
        result["synchronous"] = {
            name: storage._adapter.query("PRAGMA synchronous")[0]["synchronous"]
            for name, storage in journal._storages.items()
        }
        ready.set()
        if not start.wait(START_WAIT_SEC):
            raise RuntimeError("старт не дан")
        result.update(_drive(journal, spec))
        result["flush"] = journal.flush(timeout=10.0)
        result["close"] = journal.close()
        stats = journal.stats()
        result["boot"] = stats["boot"]
        result["journals"] = stats["journals"]
        result["bad_records"] = stats["bad_records"]
    except BaseException:  # noqa: BLE001 — любой отказ писателя делает прогон негодным, а не молчит
        result["error"] = traceback.format_exc()
        ready.set()
    Path(spec["out"]).write_text(json.dumps(result), encoding="utf-8")


def _drive(journal: Any, spec: dict) -> dict:
    """Звать журнал по расписанию ``t0 + i/rate``; в выборку — вызовы, начатые после прогрева."""
    role, rate = spec["role"], spec["rate"]
    duration, warmup = DURATION_SEC, WARMUP_SEC
    inject_ms = spec.get("inject_ms") or 0.0
    inject_at = warmup + (duration - warmup) / 2
    commands = spec.get("commands") or []
    samples: list[int] = []
    calls = ok = 0
    per_command: dict[str, int] = {}
    holder: threading.Thread | None = None
    clock = time.perf_counter
    t0 = clock()
    i = 0
    while True:
        due = i / rate
        if due >= duration:
            break
        delay = t0 + due - clock()
        if delay > 0:
            time.sleep(delay)
        elapsed = clock() - t0
        if elapsed >= duration:  # отставший писатель не доделывает хвост: недобор виден в частоте
            break
        if inject_ms and holder is None and due >= inject_at:
            taken = threading.Event()
            holder = threading.Thread(target=_hold_lock, args=(spec["documents_db"], inject_ms / 1000.0, taken))
            holder.start()
            taken.wait(40.0)
            elapsed = clock() - t0
        if role == "verdict":
            record = {"kind": "verdict", "event": "verdict", "summary": "ok", "data": {"n": i, "score": 0.97}}
            begin = time.perf_counter_ns()
            done = journal.append(record)
            spent = time.perf_counter_ns() - begin
            ok += 1 if done is True else 0
        elif role == "hot":
            begin = time.perf_counter_ns()
            seq = journal.record(
                "device_command",
                "send",
                op="move_to",
                subject="axis_1",
                origin="bench",
                outcome="ok",
                data={"n": i, "x": 12.5, "y": -3.25},
            )
            spent = time.perf_counter_ns() - begin
            ok += 1 if seq > 0 else 0
        else:  # storm: настоящий наблюдатель команд
            command = commands[i % len(commands)]
            ctx = _storm_ctx(command)
            begin = time.perf_counter_ns()
            journal.command_observer("refused", ctx)
            spent = time.perf_counter_ns() - begin
            per_command[command] = per_command.get(command, 0) + 1
        calls += 1
        if elapsed >= warmup:
            samples.append(spent)
        i += 1
    if holder is not None:
        holder.join(40.0)
    return {
        "calls": calls,
        "ok": ok,
        "samples": samples,
        "per_command": per_command,
        "achieved_rate": len(samples) / (duration - warmup),
        "injected": holder is not None,
    }


# -- прогон и оракул --------------------------------------------------------


def writer_specs(run: str) -> list[dict]:
    verdict = {"name": "verdict", "role": "verdict", "rate": VERDICT_RATE}
    if run.startswith("quiet"):
        return [verdict]
    if run in ("load", "same-file"):
        hot = [{"name": f"hot{i}", "role": "hot", "rate": rate} for i, rate in enumerate(HOT_RATES)]
        return [verdict, *hot]
    commands = ["bench_cmd_a"] if run == "storm-a" else ["bench_cmd_a", "bench_cmd_b"]
    return [verdict, {"name": "storm", "role": "storm", "rate": STORM_RATE, "commands": commands}]


def run_arm(run: str, run_dir: Path, inject_ms: float) -> dict:
    section = run_section(run_dir, same_file=run == "same-file")
    published = publish_policy(section)  # как запускатель до старта процессов: схема и политика
    if published["failed"]:
        raise RuntimeError(f"политика не опубликована: {published['failed']}")
    ctx = mp.get_context("spawn")
    start = ctx.Event()
    workers = []
    for spec in writer_specs(run):
        spec = {**spec, "section": section, "out": str(run_dir / f"{spec['name']}.json")}
        if spec["role"] == "verdict":
            spec.update(inject_ms=inject_ms, documents_db=db_paths(section)["main"])
        ready = ctx.Event()
        process = ctx.Process(target=_writer, args=(spec, ready, start), daemon=True)
        workers.append((spec, ready, process))
    problems: list[str] = []
    try:
        for _, _, process in workers:
            process.start()
        for spec, ready, _ in workers:
            if not ready.wait(START_WAIT_SEC):
                problems.append(f"{spec['name']}: не построил Journal за {START_WAIT_SEC:.0f} с")
        start.set()
        deadline = time.monotonic() + DURATION_SEC + 90.0
        for spec, _, process in workers:
            process.join(max(0.0, deadline - time.monotonic()))
            if process.is_alive():
                problems.append(f"{spec['name']}: не вышел в срок (pid {process.pid})")
    finally:
        for _, _, process in workers:  # только свои процессы
            if process.pid is not None and process.is_alive():
                process.terminate()
                process.join(10.0)

    results = []
    for spec, _, _ in workers:
        try:
            result = json.loads(Path(spec["out"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append(f"{spec['name']}: нет файла итогов")
            continue
        if "error" in result:
            problems.append(f"{spec['name']}: {result['error'].strip().splitlines()[-1]}")
            print(result["error"], file=sys.stderr)
            continue
        results.append(result)

    invalid = list(problems)
    for result in results:
        if result["achieved_rate"] < RATE_FLOOR * result["rate"]:
            invalid.append(f"{result['name']}: частота {result['achieved_rate']:.1f} < 95% от {result['rate']:.0f}/с")
        if result["role"] == "verdict":
            floor = RATE_FLOOR * VERDICT_RATE * (DURATION_SEC - WARMUP_SEC)  # 570
            if len(result["samples"]) < floor:
                invalid.append(f"вердиктов в счёте {len(result['samples'])} < {floor:.0f}")
            if inject_ms and not result["injected"]:
                invalid.append("инъекция замка не состоялась")

    mismatches = problems + (oracle(section, results) if results else ["нет итогов писателей"])
    losses = sum(
        counters[key]
        for result in results
        for counters in result["journals"].values()
        for key in ("dropped_queue", "lost_sink", "rejected_closed", "disabled")
    ) + sum(result["bad_records"] for result in results)
    return {"run": run, "results": results, "invalid": invalid, "mismatches": mismatches, "losses": losses}


def oracle(section: dict, results: list[dict]) -> list[str]:
    """Сверка прямым ``sqlite3`` по файлам (после ``flush`` и ``close`` писателей). Пустой список — сошлось."""
    out: list[str] = []
    paths = sorted(set(db_paths(section).values()))
    rows: dict[tuple[str, str, str], int] = {}
    storm_rows: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for path in paths:
        conn = sqlite3.connect(path)
        try:
            query = 'SELECT "process", "boot", "kind", COUNT(*) FROM documents GROUP BY 1, 2, 3'
            for process, boot, kind, count in conn.execute(query):
                rows[(process, boot, kind)] = rows.get((process, boot, kind), 0) + count
            query = 'SELECT "process", "boot", "op", "repeats" FROM documents WHERE "kind" = \'command_refusal\''
            for process, boot, op, repeats in conn.execute(query):
                storm_rows.setdefault((process, boot), []).append((op, repeats))
        finally:
            conn.close()

    for result in results:
        name, boot = result["name"], result["boot"]
        for journal, counters in result["journals"].items():
            if counters["queue_depth"] != 0:
                out.append(f"{name}/{journal}: queue_depth={counters['queue_depth']}")
        if result["role"] == "storm":
            got = storm_rows.get((name, boot), [])
            rows.pop((name, boot, "command_refusal"), None)
            expected = 2 * len(result["per_command"])
            if len(got) != expected:
                out.append(f"{name}: строк command_refusal {len(got)}, ждали {expected}")
            for command, calls in result["per_command"].items():
                repeats = sorted(value for op, value in got if op == command)
                if len(repeats) != 2 or repeats[-1] != calls - 1:
                    out.append(f"{name}/{command}: repeats строк {repeats}, вызовов {calls} (ждали сводку {calls - 1})")
            continue
        journal = "verdict" if result["role"] == "verdict" else "device_command"
        counters = result["journals"][journal]
        if result["role"] == "verdict":  # sync: в файле столько, сколько вызовов вернуло True
            expected = result["ok"]
        else:  # queued: вызовы с seq > 0 минус потери очереди и стока
            expected = result["ok"] - counters["dropped_queue"] - counters["lost_sink"]
        got_count = rows.pop((name, boot, journal), 0)
        if got_count != expected:
            out.append(f"{name}/{journal}: строк {got_count}, ждали {expected} (вызовов {result['calls']})")
    out.extend(f"лишние строки {key}: {count}" for key, count in rows.items())
    return out


def run_purge_lock(run_dir: Path) -> dict:
    """``purge_expired()`` журнала процесса под чужим ``BEGIN IMMEDIATE`` на ``documents.db`` (вход Р73)."""
    section = run_section(run_dir, same_file=False)
    published = publish_policy(section)
    if published["failed"]:
        raise RuntimeError(f"политика не опубликована: {published['failed']}")
    config = section["config"]
    main = config["storages"]["main"]["config"]
    # Журналы секции в documents.db, у которых есть срок: три, а не четыре, как сказано в задаче:
    # остальные три журнала лежат в hot. Паспорта не добавляются: конфиг меняется только по db_path.
    names = [n for n, p in config["journals"].items() if p.get("storage") == "main" and p.get("retention_sec")]
    journal = make_journal_sink(config)
    journal.bind_process("purger")
    invalid: list[str] = []
    try:
        for name in names:
            written = journal.append_records(
                [{"kind": name, "event": "seed", "data": {"n": i}} for i in range(PURGE_RECORDS)]
            )
            if written != PURGE_RECORDS:
                invalid.append(f"засев {name}: {written} из {PURGE_RECORDS}")
        busy = journal._storages["main"]._adapter.query("PRAGMA busy_timeout")[0]["timeout"] / 1000.0

        begin = time.perf_counter_ns()
        journal.purge_expired()
        free_sec = (time.perf_counter_ns() - begin) / 1e9

        taken = threading.Event()
        holder = threading.Thread(target=_hold_lock, args=(main["db_path"], PURGE_LOCK_SEC, taken))
        holder.start()
        taken.wait(40.0)
        begin = time.perf_counter_ns()
        removed = journal.purge_expired()
        locked_sec = (time.perf_counter_ns() - begin) / 1e9
        holder.join(40.0)

        without_policy = journal.stats()["sweep_without_policy"]
        if without_policy:
            invalid.append(f"уборка без политики: {without_policy}")
        if locked_sec < 0.9 * PURGE_LOCK_SEC:
            invalid.append(f"уборка не упёрлась в замок: {locked_sec:.3f} с")
    finally:
        journal.close()
    return {
        "run": "purge-lock",
        "invalid": invalid,
        "seconds": locked_sec,
        "free_sec": free_sec,
        "removed": removed,
        "busy_timeout": busy,
        "journals": names,
    }


# -- отчёт ------------------------------------------------------------------


def percentile(ordered: list[int], q: float) -> float:
    """Ближайший ранг по отсортированным сырым выборкам, мс."""
    if not ordered:
        return math.nan
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)] / 1e6


def spread_line(samples: list[int]) -> str:
    ordered = sorted(samples)
    return (
        f"n={len(ordered)} p50={percentile(ordered, 0.50):.3f} p99={percentile(ordered, 0.99):.3f} "
        f"max={percentile(ordered, 1.0):.3f} мс"
    )


def samples_of(runs: list[dict], role: str) -> list[int]:
    return [s for run in runs for result in run["results"] if result["role"] == role for s in result["samples"]]


def verdict_p99(run: dict) -> float:
    return percentile(sorted(samples_of([run], "verdict")), 0.99)


def target(name: str, fact: float, limit: float, unit: str, ok: bool) -> bool:
    shown = f"{fact:.3f}" if isinstance(fact, float) else str(fact)
    print(f"ЦЕЛЬ {name}: {shown}{unit} / {limit:g}{unit} {'PASS' if ok else 'FAIL'}")
    return ok


def not_judged(name: str, why: str, fact: float | None, limit: float) -> None:
    """Цель при негодном прогоне или серии. Факт по годным остаётся в строке, чтобы промах не прятался."""
    seen = "по годным выборок нет" if fact is None else f"по годным {fact:.3f} мс / {limit:g} мс"
    print(f"ЦЕЛЬ {name}: НЕ СУДИТСЯ: {why}; {seen}")


def print_run(repeat: int, run: dict) -> None:
    head = f"[повтор {repeat}] {run['run']}"
    if run["run"] == "purge-lock":
        print(
            f"ВЕЛИЧИНА purge-lock: {run['seconds']:.3f} с при замке {PURGE_LOCK_SEC:g} с, "
            f"busy_timeout {run['busy_timeout']:g} с"
        )
        print(
            f"{head}: без замка {run['free_sec']:.3f} с, удалено {run['removed']}, "
            f"журналы documents.db со сроком {run['journals']} по {PURGE_RECORDS}"
        )
        print(f"{head}: три, а не четыре, как сказано в задаче: остальные три журнала лежат в hot")
    else:
        for role, label in (("verdict", "вердикт"), ("hot", "record"), ("storm", "command_observer")):
            samples = samples_of([run], role)
            if samples:
                print(f"{head}: {label} {spread_line(samples)}")
        rates = ", ".join(f"{r['name']} {r['achieved_rate']:.1f}/{r['rate']:.0f}" for r in run["results"])
        print(f"{head}: частоты {rates}; потери {run['losses']}")
        storm = [r for r in run["results"] if r["role"] == "storm"]
        if storm:
            print(f"{head}: вызовов по командам {storm[0]['per_command']}")
        for line in run["mismatches"]:
            print(f"{head}: ОРАКУЛ НЕ СОШЁЛСЯ: {line}")
    for line in run["invalid"]:
        print(f"{head}: НЕГОДЕН: {line}")
    sys.stdout.flush()


def same_file_conclusion(load: list[dict], same: list[dict], noise: float | None, series_invalid: bool) -> None:
    """«Отдельный файл защищает»: негодных прогонов в обоих плечах нет, затем три условия поправки 77."""
    if series_invalid:
        print("same-file: вывода нет — серия негодна")
        return
    broken = sum(1 for run in load + same if run["invalid"])
    if broken:  # по выжившим не доказывается: негодным прогон мог стать как раз из-за задержек
        print(f"same-file: вывода нет: негодные прогоны {broken}")
        return
    if not (load and same and noise is not None):
        print("same-file: вывод не делается — нужны годные quiet (A и B), load и same-file в одном запуске")
        return
    load_each, same_each = list(map(verdict_p99, load)), list(map(verdict_p99, same))
    load_pool = percentile(sorted(samples_of(load, "verdict")), 0.99)
    same_pool = percentile(sorted(samples_of(same, "verdict")), 0.99)
    proven = (
        min(len(load), len(same)) >= 2  # годных повторов обоих плеч не меньше двух
        and min(same_each) > max(load_each)  # диапазоны по повторам не пересекаются
        and same_pool - load_pool > noise
    )
    print(
        f"same-file: p99 по повторам same-file {min(same_each):.3f}…{max(same_each):.3f} мс (годных {len(same)}), "
        f"load {min(load_each):.3f}…{max(load_each):.3f} мс (годных {len(load)})"
    )
    print(
        f"same-file: p99 пулов {same_pool:.3f} против {load_pool:.3f} мс, шум {noise:.3f} мс -> "
        f"«отдельный файл защищает» {'ДОКАЗАНО' if proven else 'НЕ ДОКАЗАНО'}"
    )


def report(done: dict[str, list[dict]], repeats: int) -> int:
    """Пулы, цели, шум A/A, вывод по ``same-file``.

    Возврат 1 — есть FAIL, НЕ СУДИТСЯ, негодный прогон или серия.
    """
    bad = False
    print("\n== ИТОГ (перцентили — по сырым выборкам пула годных прогонов) ==")
    arms = {
        "quiet": done.get("quiet-A", []) + done.get("quiet-B", []),
        "load": done.get("load", []),
        "same-file": done.get("same-file", []),
        "storm": done.get("storm-a", []) + done.get("storm-b", []),
    }
    series_invalid = False
    quiet = [run for run in arms["quiet"] if not run["invalid"]]
    if quiet:  # разброс — по всем годным quiet, пара A/B для него не нужна
        spread = max(map(verdict_p99, quiet)) - min(map(verdict_p99, quiet))
        print(f"quiet: разброс p99 по годным прогонам ({len(quiet)}) {spread:.3f} мс")
        if spread > QUIET_SPREAD_LIMIT_MS:
            print(f"СЕРИЯ НЕГОДНА: разброс p99 quiet {spread:.3f} мс > {QUIET_SPREAD_LIMIT_MS:g} мс")
            series_invalid = bad = True
    for arm, runs in arms.items():
        if not runs:
            continue
        good = [run for run in runs if not run["invalid"]]
        print(f"-- {arm}: прогонов {len(runs)}, годных {len(good)}")
        bad |= len(good) < len(runs)
        verdicts = sorted(samples_of(good, "verdict"))
        if verdicts:
            print(f"   вердикт {spread_line(verdicts)}")
        p99, worst = (percentile(verdicts, 0.99), percentile(verdicts, 1.0)) if verdicts else (None, None)
        if series_invalid or len(good) < len(runs) or not verdicts:  # цели вердикта не судятся
            why = "серия негодна" if series_invalid else f"годных {len(good)} из {len(runs)}"
            not_judged(f"{arm}/verdict-p99", why, p99, VERDICT_P99_MS)
            not_judged(f"{arm}/verdict-max", why, worst, VERDICT_MAX_MS)
            bad = True
        else:
            bad |= not target(f"{arm}/verdict-p99", p99, VERDICT_P99_MS, " мс", p99 <= VERDICT_P99_MS)
            bad |= not target(f"{arm}/verdict-max", worst, VERDICT_MAX_MS, " мс", worst <= VERDICT_MAX_MS)
        # storm: цена вызова судится по каждому сценарию отдельно — общий пул прячет медленный.
        scenarios = {"quiet": (), "storm": ("storm-a", "storm-b")}.get(arm, (arm,))
        for name in scenarios:
            part = done.get(name, [])
            if not part:
                continue
            part_good = [run for run in part if not run["invalid"]]
            queued = sorted(samples_of(part_good, "hot") + samples_of(part_good, "storm"))
            p99 = percentile(queued, 0.99) if queued else None
            if queued:
                print(f"   queued-вызов {name} {spread_line(queued)}")
            if series_invalid or len(part_good) < len(part) or p99 is None:  # как у вердикта
                why = "серия негодна" if series_invalid else f"годных {len(part_good)} из {len(part)}"
                not_judged(f"{name}/record-p99", why, p99, RECORD_P99_MS)
                bad = True
            else:
                bad |= not target(f"{name}/record-p99", p99, RECORD_P99_MS, " мс", p99 <= RECORD_P99_MS)
        # Потери и оракул — по всем прогонам, негодные тоже: потерянная запись не перестаёт быть потерянной.
        losses = sum(run["losses"] for run in runs)
        bad |= not target(f"{arm}/losses", losses, 0, "", losses == 0)
        mismatches = sum(len(run["mismatches"]) for run in runs)
        bad |= not target(f"{arm}/oracle", mismatches, 0, " расхождений", mismatches == 0)

    noise = None
    pairs = [
        (a, b)
        for a, b in zip(done.get("quiet-A", []), done.get("quiet-B", []))
        if not a["invalid"] and not b["invalid"]
    ]
    if pairs:
        noise = max(abs(verdict_p99(a) - verdict_p99(b)) for a, b in pairs)
        print(f"A/A: шум (max |p99 A - p99 B| по повторам) {noise:.3f} мс")
    if arms["same-file"]:
        same_file_conclusion(arms["load"], arms["same-file"], noise, series_invalid)

    purge = done.get("purge-lock", [])
    if purge:
        good = sorted(run["seconds"] for run in purge if not run["invalid"])
        bad |= len(good) < len(purge)
        print(f"-- purge-lock: прогонов {len(purge)}, годных {len(good)}")
        print("   для Р73: проверен только замок короче busy_timeout; замок длиннее этим замером не проверен")
        if good:
            print(
                f"ВЕЛИЧИНА purge-lock (разброс): min {good[0]:.3f} / медиана {good[len(good) // 2]:.3f} / "
                f"max {good[-1]:.3f} с при замке {PURGE_LOCK_SEC:g} с, busy_timeout {purge[0]['busy_timeout']:g} с"
            )

    invalid = [
        f"r{r['repeat']} {r['run']}: {'; '.join(r['invalid'])}" for v in done.values() for r in v if r["invalid"]
    ]
    print(f"негодные прогоны: {invalid if invalid else 'нет'}")
    if repeats < 5:
        print(f"ВНИМАНИЕ: повторов {repeats} < 5 — это проба скрипта, не замер")
    return 1 if bad else 0


def environment(base: Path, done: dict[str, list[dict]]) -> None:
    sha = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, check=False
    ).stdout.strip()
    print("== ОКРУЖЕНИЕ ==")
    print(f"каталог: {base}")
    print(f"SQLite {sqlite3.sqlite_version}; Python {sys.version.split()[0]}; ядер {os.cpu_count()}")
    print(f"sha {sha}{' (дерево с незакоммиченными файлами)' if dirty else ''}")
    print(f"Services.journal.__file__ = {Services.journal.__file__}")
    if base.drive.lower() != ROOT.drive.lower():
        print(f"ВНИМАНИЕ: --dir на {base.drive}, дерево на {ROOT.drive} — для замера нужен том боевого data/")
    for runs in done.values():
        for run in runs:
            for result in run.get("results", []):
                modes = {}
                for db in sorted(base.glob("*/*.db")):
                    conn = sqlite3.connect(db)
                    try:
                        modes.setdefault(db.name, set()).add(conn.execute("PRAGMA journal_mode").fetchone()[0])
                    finally:
                        conn.close()
                print(f"PRAGMA journal_mode по файлам: {modes}")
                print(f"PRAGMA synchronous соединений журнала (2 = FULL): {result['synchronous']}")
                print(f"Services.journal в писателе = {result['module_file']}")
                return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Замер 1.6: вердикт sync под нагрузкой журнала")
    parser.add_argument("--arm", choices=ARMS, help="одно плечо; без него — все")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--dir", required=True, help="временный каталог (для замера — на томе боевого data/)")
    parser.add_argument("--inject-lock-ms", type=float, default=0.0, help="чужой BEGIN IMMEDIATE на documents.db")
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("--repeats >= 1")
    sys.stdout.reconfigure(encoding="utf-8")

    parent = Path(args.dir).resolve()
    if parent.is_relative_to(ROOT) or "data" in (part.lower() for part in parent.parts):
        parser.error("--dir должен быть вне дерева и вне каталогов data/")
    parent.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="bench16-", dir=parent))  # на каждый запуск и прогон — новые файлы

    selected = [run for run in RUNS if args.arm is None or run == args.arm or run.startswith(f"{args.arm}-")]
    if args.inject_lock_ms:
        print(f"ИНЪЕКЦИЯ: чужой BEGIN IMMEDIATE на documents.db {args.inject_lock_ms:g} мс в середине счёта")
    done: dict[str, list[dict]] = {}
    for repeat in range(1, args.repeats + 1):
        shift = (repeat - 1) % len(selected)
        order = selected[shift:] + selected[:shift]
        print(f"== повтор {repeat}/{args.repeats}, порядок: {', '.join(order)}", flush=True)
        for name in order:
            run_dir = base / f"r{repeat}-{name}"
            run_dir.mkdir()
            started = time.monotonic()
            try:
                if name == "purge-lock":
                    outcome = run_purge_lock(run_dir)
                else:
                    outcome = run_arm(name, run_dir, args.inject_lock_ms)
            except Exception as exc:  # noqa: BLE001 — один прогон не роняет серию, но и не теряется
                traceback.print_exc()
                print(f"[повтор {repeat}] {name}: ПРОГОН УПАЛ: {type(exc).__name__}: {exc}")
                return 2
            outcome["repeat"] = repeat
            done.setdefault(name, []).append(outcome)
            print_run(repeat, outcome)
            print(f"[повтор {repeat}] {name}: занял {time.monotonic() - started:.1f} с", flush=True)

    environment(base, done)
    return report(done, args.repeats)


if __name__ == "__main__":
    sys.exit(main())
