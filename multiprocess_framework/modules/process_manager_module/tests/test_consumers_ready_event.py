"""H11: допуск от PM передаётся контексту плагина до initialize()."""

import os
import time
from pathlib import Path

from ...process_module.plugins.base import PluginContext
from ...process_module.plugins.testing import MockProcessServices
from ..core.process_registry import ProcessRegistry
from ..core.run_flag import RunFlag


class ConsumerGateChild(MockProcessServices):
    """Запись состояния флагов в реальном дочернем процессе."""

    def __init__(self, name, shared_resources, config):
        super().__init__(name=name, config=config)
        self._mark = Path(os.environ["CONSUMER_GATE_MARK"])

    def initialize(self) -> bool:
        ctx = PluginContext(self).with_config({}, plugin_name="source")
        self._ctx = ctx
        self._write_mark(self._mark)
        return True

    def _write_mark(self, destination: Path) -> None:
        mark = destination.with_suffix(".tmp")
        mark.write_text(
            f"{self._ctx.consumers_ready_event.is_set()} {self._ctx.run_requested}",
            encoding="utf-8",
        )
        mark.replace(destination)

    def run(self) -> None:
        pass

    def should_stop(self) -> bool:
        if self._ctx.consumers_ready_event.is_set() and not self._ctx.run_requested:
            self._write_mark(self._mark.with_suffix(".updated"))
            return True
        return False


def test_consumers_ready_event_in_child_context(tmp_path, monkeypatch) -> None:
    mark = tmp_path / "flags.txt"
    monkeypatch.setenv("CONSUMER_GATE_MARK", str(mark))
    consumers_ready = RunFlag()
    run = RunFlag(initial=True)
    registry = ProcessRegistry(run_event=run, consumers_ready_event=consumers_ready)
    process = registry.create_and_register(
        "gate_child",
        "multiprocess_framework.modules.process_manager_module.tests.test_consumers_ready_event.ConsumerGateChild",
    )
    assert process is not None
    process.start()
    try:
        assert registry.get_ready_event("gate_child").wait(30)
        assert mark.read_text(encoding="utf-8") == "False True"
        consumers_ready.set()
        run.clear()
        deadline = time.monotonic() + 5
        updated = mark.with_suffix(".updated")
        while not updated.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert updated.read_text(encoding="utf-8") == "True False"
    finally:
        registry.stop_all(timeout=5.0)


def test_context_without_pm_flags() -> None:
    ctx = PluginContext(MockProcessServices()).with_config({}, plugin_name="source")
    assert ctx.consumers_ready_event is None
    assert ctx.run_event is None
    assert ctx.run_requested is None
