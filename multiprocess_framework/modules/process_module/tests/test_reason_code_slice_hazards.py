# -*- coding: utf-8 -*-
"""F4 (device-signal-foundation) — хазард-тесты среза ключей причины: враждебный ключ из плагина или листа.

Враждебный ключ — подкласс ``str`` с бросающими ``__lt__`` / ``__gt__`` (сортировка имён) или ``__getitem__`` (срез
имени до 40 символов) либо не-``str`` с бросающим ``__eq__``. Он не должен ронять расчёт снимка в ребёнке и приём
heartbeat в мониторе: снимок считается, WARNING ровно одна, счётчик верен; в мониторе ``_last_heartbeat`` записан,
замок листов свободен, негодный лист заменён причиной ``readiness.leaf_invalid``.
Тестируются настоящие ``PluginOrchestrator.readiness_snapshot`` и ``ProcessMonitor._on_heartbeat_received``.
Ожидаемые значения — литералы.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import ProcessMonitor
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import PluginContext, ProcessModulePlugin
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

_THIS = "multiprocess_framework.modules.process_module.tests.test_reason_code_slice_hazards"
_PROC = "hz_proc"
_JOIN_S = 30.0
_STAMP = 12345.0


class LtRaises(str):
    """Подкласс ``str``: сравнение порядка бросает (равенство и хэш — как у ``str``)."""

    def __lt__(self, other: Any) -> bool:
        raise RuntimeError("hostile __lt__")

    def __gt__(self, other: Any) -> bool:
        raise RuntimeError("hostile __gt__")


class SliceRaises(str):
    """Подкласс ``str``: срез бросает."""

    def __getitem__(self, index: Any) -> str:
        raise RuntimeError("hostile __getitem__")


class EqRaises:
    """Не ``str``: хэш есть, ``__eq__`` бросает."""

    def __hash__(self) -> int:
        return 1

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("hostile __eq__")


class HzScript(ProcessModulePlugin):
    """Отдаёт то, что тест положил в ``script``."""

    name = "hz_script"
    category = "processing"
    script: Any = []

    def configure(self, ctx: PluginContext) -> None: ...

    def start(self, ctx: PluginContext) -> None: ...

    def process(self, items):
        return items

    def readiness(self, ctx: PluginContext) -> Any:
        return HzScript.script


def _boot(script: Any) -> tuple[PluginOrchestrator, MockProcessServices]:
    HzScript.script = script
    services = MockProcessServices(name=_PROC)
    services._current_process_status = "running"  # type: ignore[attr-defined]
    orch = PluginOrchestrator(services=services)
    orch.load_and_configure_managers([{"plugin_class": f"{_THIS}.HzScript", "plugin_name": HzScript.name}])
    orch.boot()
    return orch, services


def _warnings(services: MockProcessServices) -> list[str]:
    return [r["msg"] for r in services.logs if r["level"] == "WARNING" and "hz_script" in r["msg"]]


def _r(reason: str = "r1", **extra: Any) -> dict:
    return {"severity": "failure", "reason": reason, **extra}


def _four(reason: str) -> dict:
    return {"node": f"{_PROC}.hz_script", "severity": "failure", "reason": reason, "source": "readiness"}


def _full(reason: str = "r1", **extra: Any) -> dict:
    return {"node": "cam.p", "severity": "failure", "reason": reason, "source": "readiness", **extra}


def _bounded(fn: Callable[[], Any]) -> Any:
    """Вызов в daemon-потоке с join-дедлайном: зависание — красный тест."""
    box: dict[str, Any] = {}

    def _run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — исключение возвращается зовущему
            box["error"] = exc

    thread = threading.Thread(target=_run, daemon=True, name="rc-hz-bounded")
    thread.start()
    thread.join(_JOIN_S)
    assert not thread.is_alive(), "вызов завис"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _monitor() -> tuple[ProcessMonitor, list[str]]:
    process = MagicMock()
    process._process_registry = None
    logged: list[str] = []
    monitor = ProcessMonitor(process)
    process._log_warning = lambda msg, *a, **k: logged.append(str(msg))
    return monitor, logged


def _heartbeat(monitor: ProcessMonitor, sender: Any, reasons: list[dict]) -> None:
    leaf = {"ready": False, "reasons": reasons, "paused": False, "at": time.time()}
    msg = {"sender": sender, "timestamp": _STAMP, "readiness": leaf}
    _bounded(lambda: monitor._on_heartbeat_received(msg))


# --------------------------------------------------------------------------- #
# Ребёнок: PluginOrchestrator.readiness_snapshot
# --------------------------------------------------------------------------- #


def test_child_lt_raises_key_snapshot_computed_one_warning() -> None:
    """Подкласс ``str`` с бросающим ``__lt__`` в одной причине и ``b`` в другой: снимок считается три такта подряд,
    счётчик = 2 ключа x 3 такта, WARNING одна с именами ``'a'`` и ``'b'``."""
    orch, services = _boot([_r("r1", **{LtRaises("a"): 1}), _r("r2", b=2)])

    snaps = [_bounded(orch.readiness_snapshot) for _ in range(3)]

    assert all(s["reasons"] == [_four("r1"), _four("r2")] for s in snaps), snaps
    assert orch.readiness_keys_dropped == 6
    warnings = _warnings(services)
    assert len(warnings) == 1, warnings
    assert "'a'" in warnings[0] and "'b'" in warnings[0], warnings


def test_child_slice_raises_key_snapshot_computed_one_warning() -> None:
    """Подкласс ``str`` с бросающим ``__getitem__``: снимок считается, счётчик 1 за такт, WARNING одна с ``'x'``."""
    orch, services = _boot([_r("r1", **{SliceRaises("x"): 1})])

    snaps = [_bounded(orch.readiness_snapshot) for _ in range(2)]

    assert all(s["reasons"] == [_four("r1")] for s in snaps), snaps
    assert orch.readiness_keys_dropped == 2
    warnings = _warnings(services)
    assert len(warnings) == 1 and "'x'" in warnings[0], warnings


def test_child_node_key_as_str_subclass_is_cut_and_named() -> None:
    """Ключ ``node`` — подкласс ``str`` с бросающим ``__getitem__``: срезан как «лишний», имя приведено к ``str``."""
    orch, services = _boot([_r("r1", **{SliceRaises("node"): "evil"})])

    snap = _bounded(orch.readiness_snapshot)

    assert snap["reasons"] == [_four("r1")], snap
    assert orch.readiness_keys_dropped == 1
    warnings = _warnings(services)
    assert len(warnings) == 1 and "'node'" in warnings[0], warnings


def test_child_eq_raises_key_is_malformed_not_a_crash() -> None:
    """Не-``str`` ключ с бросающим ``__eq__``: форма неверна (как любой враждебный объект плагина), снимок считается."""
    orch, services = _boot([{**_r("r1"), EqRaises(): 1}])

    snap = _bounded(orch.readiness_snapshot)

    assert snap["ready"] is False
    assert snap["reasons"] == [
        {
            "node": "hz_proc.hz_script",
            "severity": "failure",
            "reason": "readiness() вернул неверную форму",
            "source": "readiness",
            "code": "readiness.malformed",
        }
    ], snap
    assert orch.readiness_keys_dropped == 0
    assert _warnings(services) == []


# --------------------------------------------------------------------------- #
# Монитор: ProcessMonitor._on_heartbeat_received
# --------------------------------------------------------------------------- #


def test_monitor_lt_raises_key_leaf_accepted_one_warning() -> None:
    """Подкласс ``str`` с бросающим ``__lt__`` + ``b`` в другой причине: лист принят без лишних ключей, счётчик 2,
    WARNING одна, время heartbeat записано, замок свободен."""
    monitor, logged = _monitor()

    _heartbeat(monitor, "cam", [_full("r1", **{LtRaises("a"): 1}), _full("r2", b=2)])

    assert monitor.readiness_snapshot()["cam"]["reasons"] == [_full("r1"), _full("r2")]
    assert monitor.leaf_drops.count == 2
    assert len(logged) == 1 and "'a'" in logged[0] and "'b'" in logged[0], logged
    assert monitor._last_heartbeat["cam"] == _STAMP
    assert not monitor._readiness_lock.locked()


def test_monitor_slice_raises_key_leaf_accepted_one_warning() -> None:
    """Подкласс ``str`` с бросающим ``__getitem__``: лист принят, счётчик 1, WARNING одна с ``'x'``."""
    monitor, logged = _monitor()

    _heartbeat(monitor, "cam", [_full("r1", **{SliceRaises("x"): 1})])

    assert monitor.readiness_snapshot()["cam"]["reasons"] == [_full("r1")]
    assert monitor.leaf_drops.count == 1
    assert len(logged) == 1 and "'x'" in logged[0], logged
    assert monitor._last_heartbeat["cam"] == _STAMP


def test_monitor_eq_raises_key_replaces_leaf_and_records_heartbeat() -> None:
    """Не-``str`` ключ с бросающим ``__eq__``: лист заменён ``readiness.leaf_invalid``, время heartbeat записано,
    замок свободен, приём не упал."""
    monitor, logged = _monitor()

    _heartbeat(monitor, "cam", [{**_full("r1"), EqRaises(): 1}])

    leaf = monitor.readiness_snapshot()["cam"]
    assert leaf["ready"] is False
    assert leaf["reasons"] == [
        {
            "node": "cam",
            "severity": "failure",
            "reason": "лист готовности негоден: cam",
            "source": "report",
            "code": "readiness.leaf_invalid",
        }
    ], leaf
    assert monitor._last_heartbeat["cam"] == _STAMP
    assert not monitor._readiness_lock.locked()
    assert logged == []


def test_monitor_int_sender_with_extra_key_is_accepted() -> None:
    """``sender`` не ``str`` (целое): срез ключа не роняет приём, WARNING одна с именем ``'x'``, время записано."""
    monitor, logged = _monitor()

    _heartbeat(monitor, 7, [_full("r1", x=1)])

    assert monitor.readiness_snapshot()[7]["reasons"] == [_full("r1")]
    assert monitor.leaf_drops.count == 1
    assert len(logged) == 1 and "'x'" in logged[0] and "7" in logged[0], logged
    assert monitor._last_heartbeat[7] == _STAMP
    assert not monitor._readiness_lock.locked()
