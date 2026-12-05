"""``CommandManager.observers_enabled`` (1.5m-fix, B): контракт и hazard-тесты автора.

Всё, что может зависнуть, идёт в daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import pickle
import threading
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.command_module.interfaces import ICommandManager

_DEADLINE_S = 5.0
_BLOCKED_WINDOW_S = 0.2


def _manager() -> CommandManager:
    manager = CommandManager(manager_name="seg")
    assert manager.initialize()
    manager.register_command("probe", lambda data: {"success": True}, metadata={"observe": "full"})
    return manager


def _start(call: Any) -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def _finish(thread: threading.Thread, box: dict[str, Any]) -> Any:
    thread.join(_DEADLINE_S)
    assert not thread.is_alive(), "вызов не завершился в срок"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _bounded(call: Any) -> Any:
    return _finish(*_start(call))


def test_contract_property_is_abstract_and_read_only() -> None:
    assert "observers_enabled" in ICommandManager.__abstractmethods__
    manager = _manager()

    with pytest.raises(AttributeError):
        manager.observers_enabled = False  # type: ignore[misc]


def test_switch_from_another_thread_is_seen() -> None:
    manager = _manager()

    _bounded(lambda: manager.set_observers_enabled(False))
    assert _bounded(lambda: manager.observers_enabled) is False

    _bounded(lambda: manager.set_observers_enabled(True))
    assert _bounded(lambda: manager.observers_enabled) is True


def test_reader_does_not_get_half_applied_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Переключатель задержан между флагом и снимком пути команды: ``False`` в это окно не приходит."""
    manager = _manager()
    phases: list[str] = []
    manager.add_observer("probe", lambda phase, ctx: phases.append(phase))
    inside, release = threading.Event(), threading.Event()
    publish = manager._publish_observers

    def held_publish(entries: Any) -> None:
        inside.set()
        release.wait(_DEADLINE_S)
        publish(entries)

    monkeypatch.setattr(manager, "_publish_observers", held_publish)
    writer, writer_box = _start(lambda: manager.set_observers_enabled(False))
    try:
        assert inside.wait(_DEADLINE_S)
        reader, reader_box = _start(lambda: manager.observers_enabled)
        reader.join(_BLOCKED_WINDOW_S)
        early = dict(reader_box)
    finally:
        release.set()
    _finish(writer, writer_box)

    assert early == {}, "читатель получил положение выключателя до конца переключения"
    assert _finish(reader, reader_box) is False
    _bounded(lambda: manager.handle_command({"command": "probe", "data": {}}))
    assert phases == []


def test_read_from_observer_callback_and_from_switching_callback_does_not_deadlock() -> None:
    manager = _manager()
    seen: list[tuple[str, bool]] = []

    def observer(phase: str, ctx: dict) -> None:
        seen.append((phase, manager.observers_enabled))
        manager.set_observers_enabled(False)
        seen.append((phase, manager.observers_enabled))

    manager.add_observer("probe", observer)

    _bounded(lambda: manager.handle_command({"command": "probe", "data": {}}))

    assert seen == [("received", True), ("received", False)]


@pytest.mark.parametrize("enabled", [True, False])
def test_switch_position_survives_pickle(enabled: bool) -> None:
    manager = CommandManager(manager_name="seg")
    manager.set_observers_enabled(enabled)

    # pickle только своего объекта: так менеджер едет в дочерний процесс при spawn.
    copy = _bounded(lambda: pickle.loads(pickle.dumps(manager)))

    assert _bounded(lambda: copy.observers_enabled) is enabled
