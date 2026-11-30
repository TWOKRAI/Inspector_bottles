"""Приёмка: привод ставится ПЕРЕД записью вердикта (слепые тесты, до реализации).

Контракт:

* на фронте «брак» сначала привод (``transit_ms > 0`` — постановка в ``ctx.scheduler``
  на ``capture_ts + transit``; ``transit_ms <= 0`` — немедленное срабатывание), затем
  запись вердикта;
* запись синхронная и может ждать диск: пока она не вернулась, привод уже сработал
  или стоит в планировщике;
* всё остальное не меняется: кадровый поток ждёт запись, вердикт один на фронт,
  отказ записи считается и приводу не мешает.

Эффект наблюдается через ``cmd_get_stats`` и ``ctx.scheduler.pending()/tick()``, а не
через имена приватных методов. Контекст — настоящий ``PluginContext``; в первой части
под ним ``MockProcessServices`` и подменные часы планировщика, во второй — настоящий
``ProcessModule`` с настоящим стором документов.

Любой вызов, способный блокироваться, идёт в daemon-потоке с дедлайном на ``join``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from multiprocess_framework.modules.process_module.core.process_module import ProcessModule
from multiprocess_framework.modules.process_module.generic.actuation_scheduler import ActuationScheduler
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.control.robot_control.plugin import RobotControlPlugin
from Services.documents import KIND_VERDICT

# --- Общее ---------------------------------------------------------------------------------------


def _bounded(fn: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Вызов в daemon-потоке с дедлайном: зависание = падение, а не висящий прогон."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - пробросим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов завис дольше {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _item(*, defective: bool = True, capture_ts: float | None = None) -> dict:
    item: dict = {
        "frame": np.zeros((32, 32, 3), dtype=np.uint8),
        "detections": [{"bbox": [1, 1, 5, 5], "center": [3, 3], "area": 1600}] if defective else [],
        "trace_id": "aa11bb22cc33dd44",
    }
    if capture_ts is not None:
        item["capture_ts"] = capture_ts
    return item


def _feed(plugin: RobotControlPlugin, item: dict) -> None:
    _bounded(lambda: plugin.process([item]))


def _stat(plugin: RobotControlPlugin, key: str) -> int:
    return _bounded(lambda: plugin.cmd_get_stats({}))[key]


class _Rig:
    """Настоящий ``PluginContext``; перехвачены дорога вердикта, широкая запись и дамп.

    ``on_write`` зовётся ВНУТРИ ``write_document`` — это и есть «момент записи».
    Часы планировщика подменные (``self.now``): объект кладётся туда, где его держит
    ``PluginContext.scheduler`` (``services._actuation_scheduler``).
    """

    def __init__(self, transit_ms: int, *, accept: bool = True, now: float = 1000.0) -> None:
        self.now = now
        self.accept = accept
        self.on_write: Callable[[], None] | None = None
        self.writes: list[str] = []
        self.journal: list[str] = []

        services = MockProcessServices(name="inspector")
        services.worker_manager = None  # type: ignore[assignment]
        self.scheduler = ActuationScheduler(lambda payload, count: payload(count), clock=lambda: self.now)
        services._actuation_scheduler = self.scheduler  # type: ignore[attr-defined]

        self.ctx = PluginContext(
            services,
            config={"min_defect_area": 500, "transit_ms": transit_ms},
            plugin_name="robot_control",
        )
        self.ctx.write_document = self._write_document  # type: ignore[method-assign]
        self.ctx.write_event = self._write_event  # type: ignore[method-assign]
        self.ctx.flight_dump = self._flight_dump  # type: ignore[method-assign]
        self.plugin = RobotControlPlugin()
        self.plugin.configure(self.ctx)

    def _write_document(self, kind: str, summary: str = "", /, **fields: Any) -> bool:
        self.writes.append(kind)
        self.journal.append("document")
        if self.on_write is not None:
            self.on_write()
        return self.accept

    def _write_event(
        self, kind: str, summary: str = "", /, *, unit: Any = None, decisive: bool = False, **fields: Any
    ) -> bool:
        self.journal.append("event")
        return True

    def _flight_dump(self, reason: str = "", /, **fields: Any) -> bool:
        self.journal.append("flight")
        return True


# --- 1. transit_ms = 0: к моменту записи привод уже сработал -------------------------------------


def test_immediate_actuator_has_fired_when_the_verdict_write_starts() -> None:
    rig = _Rig(transit_ms=0)
    fired_at_write: list[int] = []
    rig.on_write = lambda: fired_at_write.append(rig.plugin.cmd_get_stats({})["actuation_fired_items"])

    _feed(rig.plugin, _item())

    assert fired_at_write == [1]


def test_immediate_actuator_fires_before_the_write_on_every_new_front() -> None:
    """Брак, брак, годный, брак: во втором фронте сработали все три бракованных единицы."""
    rig = _Rig(transit_ms=0)
    fired_at_write: list[int] = []
    rig.on_write = lambda: fired_at_write.append(rig.plugin.cmd_get_stats({})["actuation_fired_items"])

    for defective in (True, True, False, True):
        _feed(rig.plugin, _item(defective=defective))

    assert fired_at_write == [1, 3]


# --- 2. transit_ms > 0: к моменту записи задание стоит в планировщике ----------------------------


def test_job_is_queued_for_capture_ts_plus_transit_when_the_verdict_write_starts() -> None:
    """capture_ts = 1000.0, transit = 200 мс, «сейчас» 1000.05: срок 1000.2, а не 1000.25.

    Часы двигаются прямо из ``write_document``: тик на 1000.199 не стреляет ничего,
    тик на 1000.201 стреляет одну цель.
    """
    rig = _Rig(transit_ms=200, now=1000.05)
    seen: dict[str, int] = {}

    def probe() -> None:
        seen["pending"] = rig.scheduler.pending()
        rig.now = 1000.199
        seen["fired_before_deadline"] = rig.scheduler.tick()
        rig.now = 1000.201
        seen["fired_at_deadline"] = rig.scheduler.tick()

    rig.on_write = probe

    _feed(rig.plugin, _item(capture_ts=1000.0))

    assert seen == {"pending": 1, "fired_before_deadline": 0, "fired_at_deadline": 1}


def test_a_slow_verdict_write_does_not_turn_the_actuation_into_missed() -> None:
    """Запись заняла 500 мс при транзите 200 мс: цель уже стоит, и привод её исполняет."""
    rig = _Rig(transit_ms=200, now=1000.0)

    def slow_disk() -> None:
        rig.now = 1000.5

    rig.on_write = slow_disk

    _feed(rig.plugin, _item(capture_ts=1000.0))
    rig.scheduler.tick()

    assert (_stat(rig.plugin, "actuation_fired_items"), _stat(rig.plugin, "actuation_missed_items")) == (1, 0)


# --- 3. Запись «зависла на диске» ----------------------------------------------------------------


class _HungWrite:
    """``process()`` в daemon-потоке, запись стоит на ``release`` до выхода из блока."""

    def __init__(self, rig: _Rig, item: dict) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        rig.on_write = self._block
        self.thread = threading.Thread(target=rig.plugin.process, args=([item],), daemon=True)

    def _block(self) -> None:
        self.entered.set()
        self.release.wait(10.0)

    def __enter__(self) -> _HungWrite:
        self.thread.start()
        assert self.entered.wait(5.0), "write_document не был вызван"
        return self

    def __exit__(self, *exc: object) -> None:
        self.release.set()
        self.thread.join(5.0)
        assert not self.thread.is_alive(), "process() не вернулся после освобождения записи"


def test_immediate_actuator_fires_while_the_verdict_write_is_still_hung() -> None:
    rig = _Rig(transit_ms=0)

    with _HungWrite(rig, _item()):
        assert _stat(rig.plugin, "actuation_fired_items") == 1


def test_job_is_queued_while_the_verdict_write_is_still_hung() -> None:
    rig = _Rig(transit_ms=200, now=1000.0)

    with _HungWrite(rig, _item(capture_ts=1000.0)):
        assert rig.scheduler.pending() == 1


def test_frame_thread_still_waits_for_the_verdict_write() -> None:
    """Сторож: запись не уезжает в чужой поток — ``process()`` не возвращается раньше неё."""
    rig = _Rig(transit_ms=0)

    with _HungWrite(rig, _item()) as hung:
        hung.thread.join(0.3)
        assert hung.thread.is_alive()
        assert _stat(rig.plugin, "verdicts_written") == 0

    assert _stat(rig.plugin, "verdicts_written") == 1


# --- 4. Сторож: один вердикт на фронт ------------------------------------------------------------


def test_one_verdict_per_front_while_the_actuator_serves_every_defective_frame() -> None:
    """10 кадров брака, годный, 3 кадра брака: записи только на кадрах 0 и 11."""
    rig = _Rig(transit_ms=0)
    written_on_frames: list[int] = []

    for index, defective in enumerate([True] * 10 + [False] + [True] * 3):
        before = len(rig.writes)
        _feed(rig.plugin, _item(defective=defective))
        written_on_frames += [index] * (len(rig.writes) - before)

    assert written_on_frames == [0, 11]
    assert _stat(rig.plugin, "actuation_fired_items") == 13


# --- 5. Сторож: отказ записи считается, привод срабатывает ---------------------------------------


@pytest.mark.parametrize("transit_ms", [0, 200])
def test_refused_write_is_counted_and_the_actuator_still_fires(transit_ms: int) -> None:
    rig = _Rig(transit_ms=transit_ms, accept=False, now=1000.0)

    _feed(rig.plugin, _item(capture_ts=1000.0))
    rig.now = 1000.201
    rig.scheduler.tick()

    assert _stat(rig.plugin, "verdicts_unwritten") == 1
    assert _stat(rig.plugin, "verdicts_written") == 0
    assert _stat(rig.plugin, "actuation_fired_items") == 1


def test_verdict_document_still_precedes_the_wide_record_and_the_flight_dump() -> None:
    """Сторож: переставляется только привод; порядок трёх записей фронта прежний."""
    rig = _Rig(transit_ms=0)

    _feed(rig.plugin, _item())

    assert rig.journal == ["document", "event", "flight"]


# --- 6. Настоящая проводка: ProcessModule → PluginContext → стор документов ----------------------


def _config(tmp_path: Path) -> dict[str, Any]:
    return {
        "observability_app": {
            "documents": {
                "factory": "Services.documents.wiring:make_document_sink",
                "config": {
                    "db_path": str(tmp_path / "documents.db"),
                    "retention_sec": {KIND_VERDICT: 315360000},
                    "purge_interval_sec": 3600,
                },
            }
        }
    }


@pytest.fixture
def process(tmp_path: Path):
    proc = ProcessModule("inspector", config=_config(tmp_path))
    proc._wire_observability_hub()
    try:
        yield proc
    finally:
        proc._flush_observability()


def _real_plugin(process: ProcessModule, transit_ms: int) -> tuple[RobotControlPlugin, PluginContext]:
    ctx = PluginContext(
        services=process,
        config={"min_defect_area": 500, "transit_ms": transit_ms},
        plugin_name="robot_control",
    )
    plugin = RobotControlPlugin()
    plugin.configure(ctx)
    return plugin, ctx


def _spy_on_append(process: ProcessModule, probe: Callable[[], int]) -> list[int]:
    """Снять ``probe()`` в момент, когда настоящий стор получает документ; запись настоящая."""
    seen: list[int] = []
    original = process.document_sink.append

    def append(document: dict) -> bool:
        seen.append(probe())
        return original(document)

    process.document_sink.append = append
    return seen


def test_real_wiring_immediate_actuator_has_fired_when_the_store_receives_the_verdict(
    process: ProcessModule,
) -> None:
    plugin, _ctx = _real_plugin(process, transit_ms=0)
    fired = _spy_on_append(process, lambda: plugin.cmd_get_stats({})["actuation_fired_items"])

    # Стор SQLite зовётся из того потока, что и process(): здесь это поток теста.
    plugin.process([_item()])

    assert fired == [1]
    assert process.document_sink.count(KIND_VERDICT) == 1


def test_real_wiring_job_is_queued_when_the_store_receives_the_verdict(process: ProcessModule) -> None:
    plugin, ctx = _real_plugin(process, transit_ms=200)
    pending = _spy_on_append(process, lambda: ctx.scheduler.pending())

    # capture_ts в будущем: цель не может ни устареть, ни выстрелить за время теста.
    plugin.process([_item(capture_ts=time.time() + 60.0)])

    assert pending == [1]
    assert process.document_sink.count(KIND_VERDICT) == 1


def test_real_wiring_without_the_document_plane_counts_the_loss_and_still_fires() -> None:
    proc = ProcessModule("inspector_off", config={})
    proc._wire_observability_hub()
    try:
        plugin, _ctx = _real_plugin(proc, transit_ms=0)
        plugin.process([_item()])

        stats = plugin.cmd_get_stats({})
        assert stats["verdicts_unwritten"] == 1
        assert stats["actuation_fired_items"] == 1
    finally:
        proc._flush_observability()
