# -*- coding: utf-8 -*-
"""journal_ops.py — команды ``journal.*`` для MCP: инструменты ``journal`` и ``journal_admin``.

Здесь таблица :data:`OPS`, проверка аргументов, раздача по процессам
(``drv.send_command_many``), сжатие свода и подсказки журнала для ``system_overview``.
Реестр инструментов и класс безопасности — в :mod:`backend_ctl.mcp_tools`.

Тексты отказов инструмента не повторяют значения аргументов. Счётчики разных
процессов не складываются.
"""

from __future__ import annotations

import threading
from typing import Any

from backend_ctl.protocol import _int_or_none, unwrap

#: ``op`` → (команда, область). Области — как в ``JOURNAL_COMMAND_SCOPES``.
OPS: dict[str, tuple[str, str]] = {
    "journals": ("journal.journals", "process"),
    "read": ("journal.read", "by_storage"),
    "stats": ("introspect.observability", "process"),
    "flush": ("journal.flush", "process"),
    "purge": ("journal.purge", "storage"),
    "record": ("journal.record", "process"),
}

#: ``op`` читающего и изменяющего инструмента: класс безопасности задан на инструмент.
READ_TOOL_OPS: tuple[str, ...] = ("journals", "read", "stats")
ADMIN_TOOL_OPS: tuple[str, ...] = ("flush", "purge", "record")

#: Процесс, чья карточка ``introspect.capabilities`` несёт список процессов системы.
_PM_NAME = "ProcessManager"

#: ``limit`` чтения, когда вызывающий его не дал.
READ_DEFAULT_LIMIT = 20

#: Аргументы инструмента, уходящие в ``data`` команды (``None`` не уходит).
#: ``flush`` собирается отдельно: его ``flush_timeout`` уходит под именем ``timeout``.
_COMMAND_PARAMS: dict[str, tuple[str, ...]] = {
    "read": ("journal", "where", "since", "until", "text", "after", "order", "limit"),
    "purge": ("journal",),
    "record": ("journal", "event", "summary"),
}

#: Запас ожидания ответа сверх ``flush_timeout``, сек.
_FLUSH_WAIT_MARGIN = 2.0

#: Счётчики одного журнала и всего стока, по которым обзор даёт ``journal_loss``.
_PER_JOURNAL_LOSSES = ("lost_sink", "dropped_queue")
_SINK_LOSSES = ("verifier_failed", "sweep_without_policy")


def run_journal(drv: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Инструмент ``journal``: ``journals`` / ``read`` / ``stats``."""
    return _run(drv, "journal", READ_TOOL_OPS, args)


def run_journal_admin(drv: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Инструмент ``journal_admin``: ``flush`` / ``purge`` / ``record``."""
    return _run(drv, "journal_admin", ADMIN_TOOL_OPS, args)


def _refuse(error: str) -> dict[str, Any]:
    return {"success": False, "error": error}


def _no_fan_out(error: str) -> dict[str, Any]:
    """Отказ свода целиком: ни одной команды не отправлено."""
    return {"success": False, "error": error, "by_process": {}, "missing": []}


def _is_seconds(value: Any) -> bool:
    """Число секунд, пригодное для ожидания: не ``bool``, конечное, без переполнения ``wait``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return abs(value) < threading.TIMEOUT_MAX / 2  # NaN и inf сравнение не проходят


def _is_process_spec(spec: Any) -> bool:
    if isinstance(spec, str):
        return bool(spec)
    return isinstance(spec, list) and all(isinstance(name, str) and name for name in spec)


def _run(drv: Any, tool: str, allowed: tuple[str, ...], args: dict[str, Any]) -> dict[str, Any]:
    """Все отказы по аргументам — до первого обращения к бэкенду."""
    op = args.get("op")
    if op not in allowed:
        return _refuse(f"{tool}: неизвестный op; ждётся один из: {', '.join(allowed)}")
    timeout = args.get("timeout")
    if timeout is not None and not _is_seconds(timeout):
        return _refuse("timeout: ждётся число секунд")
    process = args.get("process")
    if process is not None and not _is_process_spec(process):
        return _refuse("process: ждётся непустое имя, список имён или 'all'")

    command = OPS[op][0]
    data = {key: args[key] for key in _COMMAND_PARAMS.get(op, ()) if args.get(key) is not None}

    if op == "read":
        if not isinstance(process, str) or process == "all" or any(mark in process for mark in "*?["):
            return _refuse("read: нужен process — имя одного процесса (не список, не 'all', не узор)")
        data.setdefault("limit", READ_DEFAULT_LIMIT)
        # Страница процесса как есть: курсор ``after`` принадлежит паре (процесс, журнал).
        return unwrap(drv.send_command(process, command, data, timeout=timeout), leaf=True)

    if op in ("purge", "record"):
        journal = args.get("journal")
        if not isinstance(journal, str) or not journal:
            return _refuse(f"{op}: нужен непустой journal (строка)")
    if op == "record" and process is None:
        return _refuse("record: нужен process — имя, список имён или 'all'")
    if op == "flush" and args.get("flush_timeout") is not None:
        flush_timeout = args["flush_timeout"]
        if not _is_seconds(flush_timeout):
            return _refuse("flush_timeout: ждётся число секунд")
        data["timeout"] = flush_timeout  # диапазон проверяет сама команда
        wait = drv._default_timeout if timeout is None else timeout  # noqa: SLF001 — свой пакет
        timeout = max(wait, flush_timeout + _FLUSH_WAIT_MARGIN)

    if process == []:  # отказ без единого обращения к бэкенду
        return _no_fan_out("список процессов пуст")
    # ``capabilities()`` идёт со своим сроком: короткий ``timeout`` вызова оставил бы список
    # процессов неполученным.
    caps = drv.capabilities()
    card = caps.processes.get(_PM_NAME)
    # Без карточки PM или топологии в ``processes`` остаётся один PM: свод по нему был бы ложно успешным.
    if (card is not None and not card.ok) or (caps.processes and not caps.topology):
        return _no_fan_out("топология не получена")
    known = list(caps.processes)
    if process is None or process == "all":
        names = known
    else:
        names = [process] if isinstance(process, str) else list(dict.fromkeys(process))
    if not names:
        return _no_fan_out("список процессов пуст")

    if OPS[op][1] == "storage":
        return _ask_until_answered(drv, names, set(known), command, data, timeout)
    return _fan_out(drv, op, names, set(known), data, timeout, full=bool(args.get("full")))


def _ask(
    drv: Any, names: list[str], known: set[str], command: str, data: dict[str, Any], timeout: float | None
) -> tuple[dict[str, Any], set[str]]:
    """``(ответ по каждому имени, имена с неуспехом транспорта или конверта)``.

    Имя вне ``capabilities()`` не отправляется; вне живой топологии — не отправляется
    драйвером. Оба получают запись ``not_in_topology``, а не выпадают. Если сам запрос
    топологии внутри раздачи не удался (``batch["topology"]`` пуст), запись —
    ``topology_unavailable``: про имя ничего не известно.
    """
    addressed = [name for name in names if name in known]
    batch = drv.send_command_many(addressed, command, data, timeout=timeout) if addressed else {}
    answers = batch.get("processes", {})
    unread = set(addressed) if addressed and not batch.get("topology") else set()
    by_process = {
        name: answers[name]
        if name in answers
        else {"success": False, "error": "topology_unavailable" if name in unread else "not_in_topology"}
        for name in names
    }
    refused = {*batch.get("failed", ()), *batch.get("not_ok", ())}
    return by_process, refused | {name for name in names if name not in answers}


def _fan_out(
    drv: Any,
    op: str,
    names: list[str],
    known: set[str],
    data: dict[str, Any],
    timeout: float | None,
    *,
    full: bool,
) -> dict[str, Any]:
    """Свод ``journals`` / ``stats`` / ``flush`` / ``record``.

    Не сжимается запись без успешного ответа (timeout, отказ, ``not_in_topology``). Успешный
    ответ ``stats`` без счётчиков журнала идёт в ``missing``, но сжимается как прочие.
    """
    by_process, refused = _ask(drv, names, known, OPS[op][0], data, timeout)
    missing: list[str] = []
    for name, entry in by_process.items():
        if op == "stats":
            documents = entry.get("documents")
            journal = documents.get("journal") if isinstance(documents, dict) else None
            # ``{}`` (сбой ``Journal.stats()``) — то же, что отсутствие ключа.
            ok = name not in refused and isinstance(journal, dict) and bool(journal) and "error" not in journal
        else:
            ok = entry.get("status") == "ok"
        if not ok:
            missing.append(name)
        if full or name in refused:
            continue
        if op == "journals" and ok:
            by_process[name] = _compact_catalog(entry)
        elif op == "stats":
            by_process[name] = {
                "success": True,
                "process": entry.get("process", name),
                "documents": _drop_zeros(entry.get("documents", {})),
            }
    return {"success": not missing, "by_process": by_process, "missing": missing}


def _ask_until_answered(
    drv: Any, names: list[str], known: set[str], command: str, data: dict[str, Any], timeout: float | None
) -> dict[str, Any]:
    """Область ``storage``: по порядку до первого пригодного ответа; ``by_process`` — пройденные."""
    by_process: dict[str, Any] = {}
    done = False
    for name in names:
        entry = _ask(drv, [name], known, command, data, timeout)[0][name]
        by_process[name] = entry
        if not _cannot_serve(entry):
            done = entry.get("status") == "ok"
            break
    return {"success": done, "by_process": by_process, "missing": [] if done else list(by_process)}


def _cannot_serve(entry: dict[str, Any]) -> bool:
    """Ответ, после которого спрашивают следующий процесс."""
    reason = entry.get("reason")
    return (
        entry.get("error") in ("timeout", "not_in_topology", "topology_unavailable")
        or reason in ("journal_not_wired", "unsupported")
        or str(reason).startswith("No handler for key")
    )


def _compact_catalog(entry: dict[str, Any]) -> dict[str, Any]:
    """``journals`` без ``full``: подпись ответа и имена объявленных журналов."""
    journals = entry.get("journals")
    declared = [
        name
        for name, info in (journals.items() if isinstance(journals, dict) else ())
        if isinstance(info, dict) and info.get("declared")
    ]
    return {
        "status": entry.get("status"),
        "boot": entry.get("boot"),
        "config_rev": entry.get("config_rev"),
        "journals": declared,
    }


def _drop_zeros(value: Any) -> Any:
    """Убрать из словарей числовые ключи со значением 0; ``bool`` остаются."""
    if isinstance(value, dict):
        return {
            key: _drop_zeros(item)
            for key, item in value.items()
            if isinstance(item, bool) or not isinstance(item, (int, float)) or item != 0
        }
    if isinstance(value, list):
        return [_drop_zeros(item) for item in value]
    return value


def overview_hints(process: str, observability: Any) -> list[dict[str, Any]]:
    """Подсказки журнала из УЖЕ полученного ответа ``introspect.observability``.

    ``journal_stats_failed`` и ``journal_loss`` независимы; ``journal_loss`` — одна
    на процесс, со всеми ненулевыми счётчиками в ``detail``.
    """
    documents = unwrap(observability, "documents").get("documents")
    if not isinstance(documents, dict):
        return []
    journal = documents.get("journal")
    journal = journal if isinstance(journal, dict) else {}

    hints: list[dict[str, Any]] = []
    if "error" in journal:
        hints.append({"kind": "journal_stats_failed", "process": process, "detail": str(journal["error"])})

    counters: list[tuple[str, Any]] = [("dropped", documents.get("dropped"))]
    per_journal = journal.get("journals")
    for name, stats in per_journal.items() if isinstance(per_journal, dict) else ():
        if isinstance(stats, dict):
            counters.extend((f"{key}[{name}]", stats.get(key)) for key in _PER_JOURNAL_LOSSES)
    counters.extend((key, journal.get(key)) for key in _SINK_LOSSES)
    lost = [f"{label}={value}" for label, value in counters if (_int_or_none(value) or 0) > 0]
    if lost:
        hints.append({"kind": "journal_loss", "process": process, "detail": ", ".join(lost)})
    return hints


__all__ = ["OPS", "READ_TOOL_OPS", "ADMIN_TOOL_OPS", "run_journal", "run_journal_admin", "overview_hints"]
