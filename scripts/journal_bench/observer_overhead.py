"""Замер цены наблюдателя команд без подписчика (задача 1.7, приёмка «<= 2 %»).

Протокол: ``plans/2026-11-27_journal-unified-service/contract-v1.md``, «Дополнения поправки 15».
``CommandManager`` без ``managers``, обработчик ``lambda d: d``, прогрев, затем замер цикла
``handle_command`` по ``time.perf_counter_ns``. Каждый замер — свежий процесс интерпретатора с
``PYTHONPATH`` на одно дерево (база или новое), поэтому две версии кода не делят процесс.

Серии: чередующиеся пары (база, новое); после них — новое дерево с одним пустым подписчиком
(порога у серии нет). ``--delay-ns`` — контроль чувствительности: занятое ожидание в обработчике
ТОЛЬКО на стороне нового дерева, дельта обязана вырасти.

Как запускать и куда писать числа: ``docs/reports/2026-11-28_task-1.7-overhead.md``.
"""

import argparse
import hashlib
import importlib
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

PACKAGE = "multiprocess_framework"
MODULE_NAME = "multiprocess_framework.modules.command_module.core.command_manager"
MODULE_REL = Path("multiprocess_framework/modules/command_module/core/command_manager.py")
RESULT_MARK = "OBSERVER_OVERHEAD_RESULT "
CALLS, WARMUP, PAIRS = 20000, 2000, 5
THRESHOLD_PCT = 2.0
SAMPLE_TIMEOUT_S = 300


# --- дочерний процесс: один замер ------------------------------------------------------------------


def _check_imports(tree: Path) -> None:
    """Остановиться, если хоть один модуль фреймворка взят не из ``tree``."""
    module_file = Path(sys.modules[MODULE_NAME].__file__).resolve()
    expected = (tree / MODULE_REL).resolve()
    if module_file != expected:
        raise SystemExit(f"ЧУЖОЙ КОД: {MODULE_NAME} импортирован из {module_file}, ожидался {expected}")
    root = (tree / PACKAGE).resolve()
    for name, module in list(sys.modules.items()):
        if name != PACKAGE and not name.startswith(PACKAGE + "."):
            continue
        file = getattr(module, "__file__", None)
        if file and not Path(file).resolve().is_relative_to(root):
            raise SystemExit(f"ЧУЖОЙ КОД: {name} импортирован из {file}, ожидалось внутри {root}")


def _make_handler(delay_ns: int):
    if not delay_ns:
        return lambda d: d

    def delayed(d):
        end = time.perf_counter_ns() + delay_ns
        while time.perf_counter_ns() < end:
            pass
        return d

    return delayed


def run_child(args: argparse.Namespace) -> None:
    tree = Path(args.child_tree).resolve()
    command_manager = importlib.import_module(MODULE_NAME)
    _check_imports(tree)

    manager = command_manager.CommandManager(manager_name="bench")
    if not manager.initialize():
        raise SystemExit("CommandManager.initialize() вернул False")
    if not manager.register_command("bench", _make_handler(args.delay_ns)):
        raise SystemExit("register_command('bench') вернул False")

    observer_calls = [0]
    if args.child_subscriber:

        def noop_observer(phase, ctx):
            observer_calls[0] += 1

        manager.add_observer("bench", noop_observer)

    data = {"value": 1}
    message = {"command": "bench", "data": data}
    handle = manager.handle_command

    for _ in range(args.warmup):
        handle(message)
    # Меряем путь успеха, а не конверт ошибки: ответ обработчика обязан дойти как есть.
    probe = handle(message)
    if probe != data:
        raise SystemExit(f"handle_command вернул не ответ обработчика: {probe!r}")

    calls_before = observer_calls[0]
    start = time.perf_counter_ns()
    for _ in range(args.calls):
        handle(message)
    elapsed = time.perf_counter_ns() - start

    _check_imports(tree)  # ленивый импорт во время прогона тоже обязан быть из своего дерева
    payload = {
        "ns_per_call": elapsed / args.calls,
        "module_file": str(Path(command_manager.__file__).resolve()),
        "observer_calls": observer_calls[0] - calls_before,
    }
    print(RESULT_MARK + json.dumps(payload))


# --- родительский процесс: серии и сводка ----------------------------------------------------------


def _describe_tree(tree: Path) -> dict:
    source = tree / MODULE_REL
    if not source.is_file():
        raise SystemExit(f"Нет файла {source} — это не дерево репозитория")
    raw = source.read_bytes()
    git = subprocess.run(
        ["git", "-C", str(tree), "log", "-1", "--format=%h"], capture_output=True, text=True, timeout=30
    )
    return {
        "path": str(tree),
        "commit": git.stdout.strip() if git.returncode == 0 else f"git недоступен: {git.stderr.strip()}",
        "command_manager_sha256": hashlib.sha256(raw).hexdigest()[:12],
        "has_add_observer": b"def add_observer(" in raw,
    }


def _sample(tree: Path, args: argparse.Namespace, *, delay_ns: int, subscriber: bool) -> dict:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--child-tree",
        str(tree),
        "--calls",
        str(args.calls),
        "--warmup",
        str(args.warmup),
        "--delay-ns",
        str(delay_ns),
    ]
    if subscriber:
        command.append("--child-subscriber")
    # PYTHONDONTWRITEBYTECODE: базовое дерево только для чтения, __pycache__ туда не пишем.
    env = {**os.environ, "PYTHONPATH": str(tree), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    proc = subprocess.run(
        command, cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8", timeout=SAMPLE_TIMEOUT_S
    )
    for line in proc.stdout.splitlines():
        if proc.returncode == 0 and line.startswith(RESULT_MARK):
            return json.loads(line.removeprefix(RESULT_MARK))
    raise SystemExit(f"Замер в {tree} не удался (код {proc.returncode}):\n{proc.stdout}\n{proc.stderr}")


def _stats(values: list[float]) -> dict:
    median = statistics.median(values)
    return {
        "median": median,
        "min": min(values),
        "max": max(values),
        "spread_pct": (max(values) - min(values)) / median * 100.0,
    }


def run_parent(args: argparse.Namespace) -> None:
    base, new = Path(args.base).resolve(), Path(args.new).resolve()
    json_path = Path(args.json).resolve() if args.json else None
    if json_path is not None and not json_path.parent.is_dir():
        raise SystemExit(f"Нет каталога для --json: {json_path.parent}")
    trees = {"base": _describe_tree(base), "new": _describe_tree(new)}
    same_tree = base == new  # A/A: оценка шума, серии с подписчиком нет
    if not same_tree and not trees["new"]["has_add_observer"]:
        raise SystemExit(f"В новом дереве {new} нет add_observer — не то дерево")

    deviations = []
    if (args.calls, args.warmup, args.pairs) != (CALLS, WARMUP, PAIRS):
        deviations.append("calls/warmup/pairs не по умолчанию")
    if args.delay_ns:
        deviations.append("включена задержка --delay-ns")
    if trees["base"]["has_add_observer"] or not trees["new"]["has_add_observer"]:
        deviations.append("не пара «без наблюдателя / с наблюдателем»")

    print(f"python {sys.version.split()[0]}  {sys.executable}")
    for side, info in trees.items():
        print(
            f"{side:4s} {info['path']}  commit={info['commit']}  "
            f"sha256={info['command_manager_sha256']}  add_observer={info['has_add_observer']}"
        )
    print(f"calls={args.calls} warmup={args.warmup} pairs={args.pairs} delay_ns={args.delay_ns} (только новое дерево)")
    print("параметры приёмки: " + ("да" if not deviations else "НЕТ — " + "; ".join(deviations)))

    samples: dict[str, list[float]] = {"base": [], "new": []}
    for pair in range(1, args.pairs + 1):
        for side, tree, delay_ns in (("base", base, 0), ("new", new, args.delay_ns)):
            result = _sample(tree, args, delay_ns=delay_ns, subscriber=False)
            samples[side].append(result["ns_per_call"])
            print(f"  пара {pair}  {side:4s} {result['ns_per_call']:10.1f} нс/вызов  <- {result['module_file']}")

    observer_calls: list[int] = []
    if same_tree:
        print("base и new — одно дерево (A/A): серия с подписчиком пропущена")
    else:
        samples["new_subscriber"] = []
        for number in range(1, args.pairs + 1):
            result = _sample(new, args, delay_ns=args.delay_ns, subscriber=True)
            samples["new_subscriber"].append(result["ns_per_call"])
            observer_calls.append(result["observer_calls"])
            print(
                f"  подписчик {number}  {result['ns_per_call']:10.1f} нс/вызов  "
                f"вызовов callback={result['observer_calls']}"
            )

    summary = {side: _stats(values) for side, values in samples.items()}
    base_median = summary["base"]["median"]
    print()
    print("серия             медиана        мин       макс  разброс (макс-мин)/медиана")
    for side, stats in summary.items():
        print(
            f"{side:15s} {stats['median']:9.1f}  {stats['min']:9.1f}  {stats['max']:9.1f}  {stats['spread_pct']:6.2f} %"
        )
        if side != "base":
            stats["delta_vs_base_pct"] = (stats["median"] / base_median - 1.0) * 100.0
    print()
    print(
        f"new / base - 1 = {summary['new']['delta_vs_base_pct']:+.2f} %  "
        f"(порог {THRESHOLD_PCT:g} %; разброс base больше {THRESHOLD_PCT:g} % — критерий не решён, поправка 15)"
    )
    if "new_subscriber" in summary:
        print(
            f"new+подписчик / base - 1 = {summary['new_subscriber']['delta_vs_base_pct']:+.2f} %  (порога нет; "
            f"callback при обычной команде не зовётся, цена — поиск режима на каждой фазе)"
        )
    expected_shift_pct = args.delay_ns / base_median * 100.0
    if args.delay_ns:
        print(f"контроль: задержка {args.delay_ns} нс должна добавить к дельте не меньше {expected_shift_pct:+.2f} %")

    report = {
        "params": {"calls": args.calls, "warmup": args.warmup, "pairs": args.pairs, "delay_ns": args.delay_ns},
        "acceptance_deviations": deviations,
        "python": sys.version.split()[0],
        "trees": trees,
        "samples_ns_per_call": samples,
        "summary": summary,
        "subscriber_callback_calls": observer_calls,
        "expected_delay_shift_pct": expected_shift_pct,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if json_path is None:
        print(text)
    else:
        json_path.write_text(text + "\n", encoding="utf-8")
        print(f"JSON: {json_path}")


def main() -> None:
    new_default = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Цена наблюдателя команд без подписчика (задача 1.7).")
    parser.add_argument("--base", default=str(new_default.parent / "journal-base17"), help="дерево до наблюдателя")
    parser.add_argument("--new", default=str(new_default), help="дерево с наблюдателем")
    parser.add_argument("--calls", type=int, default=CALLS, help="замеряемых вызовов на замер")
    parser.add_argument("--warmup", type=int, default=WARMUP, help="вызовов прогрева")
    parser.add_argument("--pairs", type=int, default=PAIRS, help="пар base/new (и замеров с подписчиком)")
    parser.add_argument("--delay-ns", type=int, default=0, help="контроль: задержка в обработчике нового дерева, нс")
    parser.add_argument("--json", help="файл для JSON; без него JSON печатается в stdout")
    parser.add_argument("--child-tree", help=argparse.SUPPRESS)
    parser.add_argument("--child-subscriber", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.calls < 1 or args.pairs < 1 or args.warmup < 0 or args.delay_ns < 0:
        parser.error("нужно: calls >= 1, pairs >= 1, warmup >= 0, delay-ns >= 0")
    sys.dont_write_bytecode = True
    if args.child_tree:
        run_child(args)
    else:
        run_parent(args)


if __name__ == "__main__":
    main()
