# -*- coding: utf-8 -*-
"""Проводка Task 2.8f: комбо и список устройств получают узел ``devices.registry.<id>`` из листьев.

Настоящие ``DataReceiverBridge``, ``TelemetryViewModel``, ``GuiStateBindings`` в порядке
``app.py``; дельты и маркер конца пачки идут через ``GuiProcess._on_state_deltas_to_bridge``.
Из главного потока доставка синхронная. Наблюдается содержимое виджетов.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from PySide6.QtWidgets import QWidget

from multiprocess_framework.modules.frontend_module import TelemetryViewModel
from multiprocess_framework.modules.state_store_module.core.delta import MISSING, Delta
from multiprocess_prototype.frontend.bridge_impl import DataReceiverBridge
from multiprocess_prototype.frontend.process import GuiProcess
from multiprocess_prototype.frontend.state.bindings import GuiStateBindings
from multiprocess_prototype.frontend.widgets.tabs.services.devices_common.combo import (
    DeviceComboController,
)
from multiprocess_prototype.frontend.widgets.tabs.services.devices_common.device_list_panel import (
    DeviceListPanel,
)
from multiprocess_prototype.frontend.widgets.tabs.services.devices_common.master_detail import (
    DeviceDetailPage,
)
from multiprocess_prototype.frontend.widgets.tabs.services.devices_common.tests.test_master_detail import (
    _robot,
    _store,
)


def _wire() -> tuple[DataReceiverBridge, TelemetryViewModel, GuiStateBindings]:
    bridge = DataReceiverBridge()
    vm = TelemetryViewModel()
    bindings = GuiStateBindings(bridge, read_model=vm)
    bridge.add_state_listener(vm.on_state_delta)
    return bridge, vm, bindings


def _send_batch(bridge: DataReceiverBridge, leaves: dict[str, Any]) -> None:
    deltas = [Delta(path=p, old_value=MISSING, new_value=v, source="test") for p, v in leaves.items()]
    GuiProcess._on_state_deltas_to_bridge(SimpleNamespace(_bridge=bridge), deltas)


_REGISTRY_LEAVES = {
    "devices.registry.r1.id": "r1",
    "devices.registry.r1.name": "Робот 1",
    "devices.registry.r1.kind": "robot",
    "devices.registry.r1.transport.port": 502,
}


def test_combo_gets_device_from_leaf_deltas(qtbot) -> None:
    bridge, vm, bindings = _wire()
    combo = DeviceComboController(kind="robot", presenter=MagicMock(), bindings=bindings)
    qtbot.addWidget(combo.widget())
    assert combo._combo.count() == 0

    _send_batch(bridge, _REGISTRY_LEAVES)

    assert combo._combo.count() == 1
    assert combo._combo.currentText() == "Робот 1 (r1) [? нет данных]"
    assert combo.current_device_id() == "r1"


def test_device_list_rereads_recipe_on_leaf_deltas(qtbot) -> None:
    bridge, vm, bindings = _wire()
    store = _store([])
    panel = DeviceListPanel(kind="robot", recipe_store=store, bindings=bindings)
    qtbot.addWidget(panel)
    assert panel.current_device_ids() == []

    # Рецепт меняется мимо панели: перечитать его она может только по дельте реестра.
    store.upsert(_robot("r1"))
    _send_batch(bridge, _REGISTRY_LEAVES)

    qtbot.waitUntil(lambda: panel.current_device_ids() == ["r1"], timeout=2000)


def test_link_updates_touch_only_the_changed_row(qtbot, monkeypatch) -> None:
    """Частые тики не сбрасывают выбор и не откладывают показ перехода до паузы в потоке."""
    bridge, vm, bindings = _wire()
    _send_batch(bridge, _REGISTRY_LEAVES)
    store = _store([_robot("r1"), _robot("r2")])
    panel = DeviceListPanel(kind="robot", recipe_store=store, bindings=bindings)
    combo = DeviceComboController(kind="robot", presenter=MagicMock(), bindings=bindings)
    qtbot.addWidget(panel)
    qtbot.addWidget(combo.widget())
    # Дождаться обновления от replay реестра до измерения влияния тиков связи.
    qtbot.waitUntil(lambda: not panel._debounce.isActive(), timeout=2000)
    panel.select_device("r2")
    first, other = panel._list.item(0), panel._list.item(1)
    original = other.text()
    rebuild = MagicMock(wraps=combo._rebuild_combo)
    monkeypatch.setattr(combo, "_rebuild_combo", rebuild)
    path = "devices.state.r1.conn"
    for raw, text in [
        ("connecting", "подключение"),
        ("connected", "связь есть"),
        ("disconnecting", "отключение"),
        ("disconnected", "отключено"),
        ("error", "ошибка связи"),
        ("failed", "попытки исчерпаны"),
    ]:
        _send_batch(bridge, {path: {"conn": raw, "ts": 1}})
        assert text in first.toolTip()
        assert text in combo._combo.currentText()
    for tick in range(2, 50):
        _send_batch(bridge, {path: {"conn": "failed", "ts": tick}})
    assert first.text().startswith("✕")
    assert other.text() == original and panel._list.currentItem() is other
    assert not panel._debounce.isActive()
    rebuild.assert_not_called()


def test_link_before_registry_and_deleted_link(qtbot) -> None:
    bridge, vm, bindings = _wire()
    combo = DeviceComboController(kind="robot", presenter=MagicMock(), bindings=bindings)
    qtbot.addWidget(combo.widget())
    path = "devices.state.r1.conn"
    _send_batch(bridge, {path + ".conn": "connected", path + ".ts": 7})
    _send_batch(bridge, _REGISTRY_LEAVES)
    assert "связь есть" in combo._combo.currentText()
    gone = Delta(path=path, old_value={"conn": "connected"}, new_value=MISSING, source="test")
    GuiProcess._on_state_deltas_to_bridge(SimpleNamespace(_bridge=bridge), [gone])
    assert combo._combo.currentText().endswith("[? нет данных]")


def test_detail_replays_only_its_device_and_reacts_to_removal(qtbot) -> None:
    bridge, vm, bindings = _wire()
    path = "devices.state.r1.conn"
    _send_batch(bridge, {path: {"conn": "failed"}, "devices.state.r2.conn": "connected"})
    detail = DeviceDetailPage(
        device_id="r1", name="Робот", inner_widget=QWidget(), devices_presenter=MagicMock(), bindings=bindings
    )
    qtbot.addWidget(detail)
    assert detail._conn_label.text() == "✕ попытки исчерпаны"
    _send_batch(bridge, {"devices.state.r2.conn": "error"})
    assert detail._conn_label.text() == "✕ попытки исчерпаны"
    _send_batch(bridge, {path: "disconnecting"})
    assert detail._conn_label.text() == "◌ отключение…"
    _send_batch(bridge, {path: {"conn": "disconnected"}})
    assert detail._conn_label.text() == "○ отключено"
    gone = Delta(path=path, old_value={"conn": "disconnected"}, new_value=MISSING, source="test")
    GuiProcess._on_state_deltas_to_bridge(SimpleNamespace(_bridge=bridge), [gone])
    assert detail._conn_label.text() == "? нет данных"
