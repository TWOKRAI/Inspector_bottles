# -*- coding: utf-8 -*-
"""Приёмка стенда камер через backend_ctl: опрос камерных плагинов и считывателей, таблица, JSON, код выхода.

Бэкенд поднимается отдельно (``BACKEND_CTL=1 ... --headless --autostart``), скрипт только читает::

    python -m backend_ctl.probes.camera_stand_probe --port 8765 --processes p1,p2 \
        [--plugins n1,n2] [--lossless] [--transport p1,p2,gui] --seconds 60 --interval 5 --out stand.json

Без дополнительных флагов проверяется работоспособность. Для проверки потерь на общем ядре
добавить ``--lossless``. В ``--transport`` перечислять только обязательные узлы передачи,
без веток предпросмотра, где разрешена замена свежим кадром. Проверяются абсолютные
счётчики с запуска, в том числе вытеснение до перехода в running. Время опросов хранится
в ``poll_offsets_s``, в ``observations`` входят только успешные чтения. Отказ чтения делает
вердикт отрицательным. Эти метрики не доказывают показ каждого кадра на экране.

Источники на ядре ``camera_device`` (MVS и ``code_reader_device``): каждые ``--interval`` секунд блок
``processes.<p>.state.plugins.<n>`` командой ``state.get`` и уровни ``introspect.telemetry``
(опрос, публикацию телеметрии скрипт не включает); опрос удачен, только если пришли оба ответа.
Старый ``CodeReaderSdkPlugin`` читается для совместимости из блока ``processes.<p>.state.code_reader_sdk``:
достаточно ``state.get`` с dict, содержащим ``device_held`` и ``device_state``; уровни ему не нужны.
С ``--plugins code_reader_sdk`` этот legacy-источник читается явно, а камерное чтение продолжается всегда.

Прошлые числа вместо неудачного опроса не подставляются. Процесс «не прочитался»
(``detect_failed`` в конце прогона) — только если неудачны оба чтения, камерное и считывателя;
чтение, которое не проводилось (``--plugins`` без ``code_reader_sdk``), не в счёт, решает камерное.

Код 0 означает «каждый процесс из ``--processes`` дал хотя бы один источник, каждый источник
наблюдался и его ``frames`` росли». Код 1 — причины лежат в ``failures`` источника и в ``errors``
отчёта. Код 2 — неверные аргументы. Набор источников определяется дважды, в начале и в конце:
источник, появившийся только в конце, получает ``no_samples``.

Числа, которых legacy-считыватель не отдаёт (``fps_mean``, ``fps_min``, ``param_errors_count``,
``lost_frames``, ``incomplete``, ``lost_packets``, ``trigger_missed``, ``link_state``,
``link_outages``, ``link_attempts``), в JSON — ``null``, не 0; ``fps`` из разности кадров не
вычисляется: проба показывает только то, что отдал прибор, а вычисленное число выглядело бы
измеренным (рост кадров уже проверяет ``frames_stalled``). В таблице на stdout пустое значение
(``None``) печатается словами ``нет данных`` — во всех строках одинаково.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

from backend_ctl import BackendDriver
from backend_ctl.protocol import unwrap

_TIMEOUT_S = 5.0
# Имя источника-считывателя: ключ его блока в state процесса и имя строки отчёта.
_READER = "code_reader_sdk"
# Пустая ячейка таблицы (значение None): одна пометка для всех строк, и камерных тоже.
_NO_DATA = "нет данных"
# Метрики, без которых вердикт не выносится.
_REQUIRED = ("frames", "dropped", "errors")
# Метрики, которые уходят в JSON значением последнего удачного опроса.
_LAST_METRICS = (
    "frames",
    "dropped",
    "errors",
    "param_errors_count",
    "lost_frames",
    "incomplete",
    "lost_packets",
    "trigger_missed",
)
_COLUMNS = (
    "samples",
    "failed_polls",
    "fps_mean",
    "fps_min",
    "frames",
    "dropped",
    "errors",
    "state",
    "link_state",
    "link_outages",
)

# Один удачный опрос: (блок state, уровни плагина).
type Sample = tuple[dict, dict]


def _dig(node: Any, *keys: str) -> dict | None:
    """Вложенный dict по ключам; нет ключа или не dict — ``None``."""
    for key in keys:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else None


def _num(value: Any) -> float | None:
    """Конечное число или ``None``: NaN прошёл бы проверку ``> 0`` как «потерь нет»."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _ask(call: Callable[[], Any], what: str) -> dict:
    """Ответ драйвера, развёрнутый до нагрузки; исключение — в stderr и пустой dict (неудачный опрос)."""
    try:
        return unwrap(call(), leaf=True)
    except Exception as exc:  # noqa: BLE001 — отказ вызова считается неудачным опросом, не роняет отчёт
        print(f"[camera_stand] {what}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {}


def _state_value(drv: Any, path: str) -> dict | None:
    leaf = _ask(
        lambda: drv.send_command("ProcessManager", "state.get", {"path": path}, timeout=_TIMEOUT_S),
        f"state.get {path}",
    )
    return _dig(leaf, "value") if leaf.get("status") == "ok" else None


def _telemetry_levels(drv: Any, process: str) -> dict:
    """Снимок телеметрии процесса, включая плагины и транспорт."""
    leaf = _ask(lambda: drv.introspect_telemetry(process, timeout=_TIMEOUT_S), f"introspect.telemetry {process}")
    return _dig(leaf, "levels") or {}


def _check_transport(
    report: dict, process: str, state: dict, elapsed: float, *, lossless: bool = False, has_executor: bool = False
) -> None:
    """Счётчики SHM обязательны. Отставание исполнителя есть только у процессов с конвейером."""
    shm = _dig(state, "shm") or {}
    keys = (
        "torn_reads",
        "queue_data_evicted",
        "stale_drops",
        "loan_exhausted",
        "restore_failures",
        "door_drops",
        "errors_delivery_failed",
    )
    counters = {name: _num(shm.get(name)) for name in keys}
    if "not_inspected_door" in shm:
        counters["not_inspected_door"] = _num(shm["not_inspected_door"])
    for key in (
        "lag_dropped_items",
        "not_inspected_handled",
        "not_inspected_lag",
        "not_inspected_stale_restore",
        "not_inspected_stale_exec",
    ):
        if key in state:
            counters[key] = _num(state[key])
    # При ошибке get_cycle_metrics в workers остаётся исполнитель без счётчиков.
    # Его нельзя принять за простой источник. Однажды замеченные показатели обязательны до конца.
    samples = report.setdefault("transport", {}).setdefault(process, [])
    executor_keys = ("not_inspected_handled", "paused_bypass_items", "plugin_process_failures")
    executor_seen = has_executor or any(key in state for key in executor_keys)
    for key in executor_keys:
        if key in state or (lossless and executor_seen):
            counters[key] = _num(state.get(key))
    if lossless and samples:
        for key in samples[-1]:
            if key != "elapsed_s":
                counters.setdefault(key, None)
        if executor_seen and "not_inspected_handled" not in samples[-1]:
            report["errors"].append(f"late_executor:{process}")
    samples.append({"elapsed_s": elapsed, **counters})
    for name, value in counters.items():
        reason = f"transport:{process}:{name}" if value is not None else f"missing_transport:{process}:{name}"
        if value != 0 and reason not in report["errors"]:
            report["errors"].append(reason)


def _camera_read(drv: Any, process: str, wanted: list[str] | None) -> tuple[list[str] | None, bool]:
    """Камерное чтение процесса: (имена камерных плагинов, чтение удачно). Имена ``None`` — не прочиталось."""
    blocks = _state_value(drv, f"processes.{process}.state.plugins")
    if blocks is None:
        return None, False
    if wanted is not None:
        # Имя считывателя среди камерных блоков не ищется: его источник — отдельный блок state.
        return [n for n in wanted if n != _READER and isinstance(blocks.get(n), dict)], True
    return [n for n, b in blocks.items() if isinstance(b, dict) and "device_held" in b and "link" in b], True


def _reader_read(drv: Any, process: str) -> tuple[dict | None, bool]:
    """Чтение считывателя: (блок-источник, чтение удачно). Источник — dict с обоими ключами-признаками."""
    path = f"processes.{process}.state.{_READER}"
    leaf = _ask(
        lambda: drv.send_command("ProcessManager", "state.get", {"path": path}, timeout=_TIMEOUT_S),
        f"state.get {path}",
    )
    if leaf.get("status") != "ok":
        return None, False
    block = leaf.get("value")
    if isinstance(block, dict) and "device_held" in block and "device_state" in block:
        return block, True
    return None, True


def _summarize(samples: list[Sample], failed_polls: int) -> dict:
    """Строка отчёта плагина с кодами причин отказа в ``failures``."""
    block, metrics = samples[-1] if samples else ({}, {})
    link = _dig(block, "link") or {}
    fps = [v for _, m in samples if (v := _num(m.get("fps"))) is not None]
    frames = [_num(m.get("frames")) for _, m in samples]
    errors = [v for _, m in samples if (v := _num(m.get("errors"))) is not None]
    last = {name: _num(metrics.get(name)) for name in _LAST_METRICS}

    failures: list[str] = []
    if not samples:
        failures.append("no_samples")
    elif len(samples) == 1:
        failures.append("too_few_samples")
    if failed_polls:
        failures.append("failed_poll")
    if samples:
        failures += [f"missing_metric:{name}" for name in _REQUIRED if last[name] is None]
        if block.get("state") != "grabbing":
            failures.append("state_not_grabbing")
        if last["dropped"] is not None and last["dropped"] > 0:
            failures.append("dropped")
        if link.get("state") == "lost":
            failures.append("link_lost")
        if last["errors"] is not None and last["errors"] > errors[0]:
            failures.append("errors_grew")
    if len(samples) > 1:
        # Положительное доказательство: оба числа есть и последнее больше предпоследнего.
        prev, cur = frames[-2], frames[-1]
        if prev is None or cur is None or not cur > prev:
            failures.append("frames_stalled")
        if any(b < a for a, b in pairwise(f for f in frames if f is not None)):
            failures.append("frames_reset")

    return {
        "failures": failures,
        "failed_polls": failed_polls,
        "samples": len(samples),
        "fps_mean": sum(fps) / len(fps) if fps else None,
        "fps_min": min(fps) if fps else None,
        **last,
        "state": block.get("state"),
        "link_state": link.get("state"),
        "link_outages": link.get("outages"),
        "link_attempts": link.get("attempts"),
        "identity_serial": (_dig(block, "identity") or {}).get("serial"),
    }


def _check_lossless(row: dict, samples: list[Sample], *, reader: bool = False) -> None:
    """Проверить все опросы общего ядра. Счётчики накопительные, включая старт."""
    failures = row["failures"]
    counters = (
        "source_skipped_total",
        "frame_callback_errors",
        "dropped",
        "overwritten",
        "incomplete",
        "lost_packets",
        "lost_frames",
        "trigger_lost",
        "trigger_missed",
        "errors",
        "param_errors_count",
    )
    result_keys = ("ok", "no_code", "bad_code") if reader else ()
    previous = None
    last_capture = None
    previous_results = {}
    for block, metrics in samples:
        for name in counters:
            value = _num(metrics.get(name))
            if value is None:
                failures.append(f"missing_metric:{name}")
            elif value != 0:
                failures.append(name)
        link = _dig(block, "link") or {}
        if block.get("state") != "grabbing" or link.get("state") != "up" or _num(link.get("outages")) != 0:
            failures.append("unstable_stream")
        frames = _num(metrics.get("frames"))
        if frames is None or frames < 0:
            failures.append("invalid_frames")
        elif previous is not None and frames == previous:
            failures.append("frames_stalled")
        captured = _num(metrics.get("captured_total"))
        pending = _num(metrics.get("pending"))
        if captured is None or pending is None or not 0 <= pending <= captured:
            failures.append("invalid_capture_counts")
        elif last_capture is not None and captured <= last_capture:
            failures.append("capture_stalled_or_reset")
        last_capture = captured
        if reader:
            results = {key: _num(metrics.get(key)) for key in result_keys}
            for key, value in results.items():
                if value is None or value < 0:
                    failures.append(f"invalid_result:{key}")
                elif value < previous_results.get(key, 0):
                    failures.append(f"reset_result:{key}")
                else:
                    previous_results[key] = value
            # Публикации независимы. Несогласованный снимок не доказывает потерю,
            # но и положительного заключения по нему дать нельзя.
            if None not in results.values() and sum(results.values()) != frames:
                failures.append("reader_counts_inconsistent")
        previous = frames
    if len(samples) >= 2 and not row["failed_polls"]:
        first, last = samples[0][1], samples[-1][1]
        row["observed_delta"] = {
            key: last[key] - first[key]
            for key in ("frames", "captured_total", "pending", *counters, *result_keys)
            if _num(first.get(key)) is not None and _num(last.get(key)) is not None
        }
    row["failures"] = list(dict.fromkeys(failures))
    row["observations"] = [
        {"state": b.get("state"), "link": b.get("link"), "identity": b.get("identity"), "metrics": m}
        for b, m in samples
    ]


def _summarize_reader(blocks: list[dict], failed_polls: int) -> dict:
    """Строка отчёта считывателя с теми же кодами причин; числа — из блока, неотдаваемое — ``None``."""
    block = blocks[-1] if blocks else {}
    frames = [_num(b.get("frames")) for b in blocks]
    errors = [v for b in blocks if (v := _num(b.get("errors"))) is not None]
    last = {name: _num(block.get(name)) for name in _REQUIRED}

    failures: list[str] = []
    if not blocks:
        failures.append("no_samples")
    elif len(blocks) == 1:
        failures.append("too_few_samples")
    if failed_polls:
        failures.append("failed_poll")
    if blocks:
        failures += [f"missing_metric:{name}" for name in _REQUIRED if last[name] is None]
        if block.get("device_state") != "running":
            failures.append("state_not_grabbing")
        if last["dropped"] is not None and last["dropped"] > 0:
            failures.append("dropped")
        if last["errors"] is not None and last["errors"] > errors[0]:
            failures.append("errors_grew")
    if len(blocks) > 1:
        # Положительное доказательство: оба числа есть и последнее больше предпоследнего.
        prev, cur = frames[-2], frames[-1]
        if prev is None or cur is None or not cur > prev:
            failures.append("frames_stalled")
        if any(b < a for a, b in pairwise(f for f in frames if f is not None)):
            failures.append("frames_reset")

    device = block.get("device")
    return {
        "failures": failures,
        "failed_polls": failed_polls,
        "samples": len(blocks),
        "fps_mean": None,
        "fps_min": None,
        **last,
        "param_errors_count": None,
        "lost_frames": None,
        "incomplete": None,
        "lost_packets": None,
        "trigger_missed": None,
        "state": block.get("device_state"),
        "link_state": None,
        "link_outages": None,
        "link_attempts": None,
        "identity_serial": device.get("serial") if isinstance(device, dict) else None,
    }


def _observe(drv: Any, args: argparse.Namespace, report: dict) -> None:
    """Опросить стенд и заполнить ``report``."""
    processes: list[str] = args.processes
    want_reader = args.plugins is None or _READER in args.plugins
    cameras: dict[str, list[str]] = {}
    readers: dict[str, bool] = {}
    for p in processes:
        found, _ = _camera_read(drv, p, args.plugins)
        cameras[p] = found or []
        readers[p] = want_reader and _reader_read(drv, p)[0] is not None

    samples: dict[tuple[str, str], list] = {(p, n): [] for p in processes for n in cameras[p]}
    samples.update({(p, _READER): [] for p in processes if readers[p]})
    failed = dict.fromkeys(samples, 0)

    ticks = int(args.seconds / args.interval + 1e-9) + 1
    start = time.monotonic()
    for tick in range(ticks if samples else 0):
        time.sleep(max(0.0, start + tick * args.interval - time.monotonic()))
        elapsed = time.monotonic() - start
        if args.lossless:
            report.setdefault("poll_offsets_s", []).append(elapsed)
        snapshots = {}
        for p in processes:
            if cameras[p]:
                blocks = {n: _state_value(drv, f"processes.{p}.state.plugins.{n}") for n in cameras[p]}
                snapshots[p] = _telemetry_levels(drv, p)
                levels = _dig(snapshots[p], "state", "plugins") or {}
                for n, block in blocks.items():
                    metrics = _dig(levels, n)
                    if block is None or metrics is None:
                        failed[(p, n)] += 1
                    else:
                        samples[(p, n)].append((block, metrics))
            if readers[p]:
                block, _ = _reader_read(drv, p)
                if block is None:
                    failed[(p, _READER)] += 1
                else:
                    samples[(p, _READER)].append(block)
        for p in args.transport:
            snapshot = snapshots[p] if p in snapshots else _telemetry_levels(drv, p)
            _check_transport(
                report,
                p,
                _dig(snapshot, "state") or {},
                elapsed,
                lossless=args.lossless,
                has_executor="pipeline_executor" in (_dig(snapshot, "workers") or {}),
            )

    # Повторное определение набора: источник, которого не было в начале, не наблюдался — это не зелёный.
    for p in processes:
        late, camera_ok = _camera_read(drv, p, args.plugins)
        reader_ok: bool | None = None  # чтение не проводилось — в вердикте не участвует
        if want_reader:
            block, reader_ok = _reader_read(drv, p)
            if block is not None and not readers[p]:
                readers[p] = True
                samples[(p, _READER)], failed[(p, _READER)] = [], 0
        # «Не прочитался» — только когда неудачны оба чтения (камерное и считывателя).
        if not camera_ok and reader_ok is not True:
            report["errors"].append(f"detect_failed:{p}")
        for n in late or []:
            if n not in cameras[p]:
                cameras[p].append(n)
                samples[(p, n)], failed[(p, n)] = [], 0

    for p in processes:
        if not cameras[p] and not readers[p]:
            report["errors"].append(f"no_camera_plugin:{p}")
        rows = {n: _summarize(samples[(p, n)], failed[(p, n)]) for n in cameras[p]}
        if readers[p]:
            rows[_READER] = _summarize_reader(samples[(p, _READER)], failed[(p, _READER)])
        if args.lossless:
            for name, row in rows.items():
                if name == _READER:
                    row["failures"].append("loss_metrics_unavailable")
                else:
                    _check_lossless(row, samples[(p, name)], reader=name == "code_reader_device")
        report["processes"][p] = {"plugins": rows}
    for n in args.plugins or []:
        if not any(n in cameras[p] or (n == _READER and readers[p]) for p in processes):
            report["errors"].append(f"plugin_not_found:{n}")


def _passed(report: dict, processes: list[str]) -> bool:
    """Положительный вердикт: ошибок нет, у каждого процесса есть плагины и ни у одного нет причин отказа."""
    if report["errors"]:
        return False
    for p in processes:
        plugins = report["processes"].get(p, {}).get("plugins")
        if not plugins or any(row["failures"] for row in plugins.values()):
            return False
    return True


def _print_table(report: dict) -> None:
    rows: list[tuple[str, ...]] = [("process", "plugin", *_COLUMNS, "failures")]
    for p, entry in report["processes"].items():
        for n, row in entry["plugins"].items():
            cells = [
                f"{v:.1f}" if isinstance(v, float) else _NO_DATA if v is None else str(v)
                for v in map(row.get, _COLUMNS)
            ]
            rows.append((p, n, *cells, ",".join(row["failures"]) or "ok"))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
    for error in report["errors"]:
        print(f"ERROR {error}")


def _names(text: str) -> list[str]:
    names = [part.strip() for part in text.split(",") if part.strip()]
    if not names:
        raise argparse.ArgumentTypeError("пустой список")
    return names


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("нужно конечное число >= 0")
    return value


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="camera_stand_probe", description="Приёмка стенда камер через backend_ctl.")
    parser.add_argument("--port", type=int, default=None, help="порт backend_ctl (по умолчанию env или 8765)")
    parser.add_argument("--processes", type=_names, action="extend", required=True, help="процессы через запятую")
    parser.add_argument(
        "--plugins", type=_names, action="extend", default=None, help="плагины через запятую (иначе все камерные)"
    )
    parser.add_argument("--seconds", type=_seconds, default=60.0)
    parser.add_argument(
        "--transport",
        type=_names,
        action="extend",
        default=[],
        help="проверять потери при передаче в обязательных процессах, без необязательного предпросмотра",
    )
    parser.add_argument(
        "--lossless",
        action="store_true",
        help="требовать нулевые счётчики потерь и ошибок с запуска и рост frames между всеми опросами "
        "(интервал должен превышать период обновления метрик), сохранить наблюдения",
    )
    parser.add_argument("--interval", type=_seconds, default=5.0)
    parser.add_argument("--out", type=Path, required=True, help="файл JSON-отчёта")
    args = parser.parse_args(argv)
    # Повтор флага складывается (extend); дубль имени опросил бы его дважды за такт — ложный frames_stalled.
    args.processes = list(dict.fromkeys(args.processes))
    args.transport = list(dict.fromkeys(args.transport))
    if args.plugins is not None:
        args.plugins = list(dict.fromkeys(args.plugins))
    if args.interval <= 0:
        parser.error("--interval должен быть > 0")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    args.out.unlink(missing_ok=True)  # отчёт прошлого прогона не должен читаться как этот
    report: dict = {"processes": {}, "errors": []}
    try:
        with BackendDriver(port=args.port) as drv:
            _observe(drv, args, report)
    except Exception as exc:  # noqa: BLE001 — нет соединения и т.п.: отчёт с причиной и код 1
        print(f"[camera_stand] {type(exc).__name__}: {exc}", file=sys.stderr)
        report["errors"].append(f"driver:{type(exc).__name__}: {exc}")

    code = 0 if _passed(report, args.processes) else 1
    report["exit_code"] = code
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_table(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
