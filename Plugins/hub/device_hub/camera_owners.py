"""Camera owner snapshots delivered by StateProxy. No camera SDK in the hub."""

from __future__ import annotations

import threading
from copy import deepcopy

from Services.device_hub.drivers.camera_mirror_driver import CameraKey, fresh
from Services.device_hub.registry.entry import camera_key


class CameraOwners:
    """One bounded row per publisher. A single set replaces identity and parameters together."""

    def __init__(self, ctx):
        self._lock = threading.Lock()
        self._ctx = ctx
        self._publishers: dict[tuple[str, str], CameraKey] = {}
        self._rows: dict[CameraKey, dict[tuple[str, str], dict]] = {}
        self._conflicts: set[CameraKey] = set()
        self._sub_id = None
        self._closed = False
        self._count = 0
        self._last = 0.0

    def start(self):
        proxy = self._ctx.state_proxy
        if callable(getattr(proxy, "subscribe", None)):
            self._sub_id = proxy.subscribe(
                "processes.*.state.camera_owners.*", self.receive, exclude_self=True, sync=False
            )

    def close(self):
        with self._lock:
            self._closed = True
            self._rows.clear()
            self._publishers.clear()
            sub_id, self._sub_id = self._sub_id, None
        if sub_id is not None:
            self._ctx.state_proxy.unsubscribe(sub_id, timeout=0.2)

    def counters(self):
        with self._lock:
            return len(self._publishers), self._count, self._last

    def receive(self, deltas):
        errors = []
        with self._lock:
            if self._closed:
                return
            changed = set()
            for delta in deltas:
                parts = delta.path.split(".")
                if len(parts) != 5 or parts[0] != "processes" or parts[2:4] != ["state", "camera_owners"]:
                    continue
                publisher = parts[1], parts[4]
                row = None if delta.is_delete else delta.new_value
                self._count += 1
                previous = self._publishers.pop(publisher, None)
                if previous is not None:
                    changed.add(previous)
                    del self._rows[previous][publisher]
                    if not self._rows[previous]:
                        del self._rows[previous]
                if not isinstance(row, dict):
                    continue
                key = camera_key("camera", {"driver": row.get("driver"), "identity": row.get("device")})
                if key is None or type(row.get("ts")) not in (float, int):
                    continue
                self._last = row["ts"]
                self._publishers[publisher] = key
                self._rows.setdefault(key, {})[publisher] = dict(row, process=publisher[0], plugin=publisher[1])
                changed.add(key)
            for key in changed:
                view = self._lookup(key)
                if view and view.get("conflict"):
                    if key not in self._conflicts:
                        errors.append(view["conflict"])
                    self._conflicts.add(key)
                else:
                    self._conflicts.discard(key)
        for error in errors:
            self._ctx.health.report_error(RuntimeError(error), context="device_hub.camera_owner")

    def _lookup(self, key: CameraKey) -> dict | None:
        candidates = self._rows.get(key, {}).values()
        active = [row for row in candidates if fresh(row) and row.get("device_held") is True]
        if len(active) > 1:
            names = sorted(f"{r['process']}.{r['plugin']}" for r in active)
            return {"conflict": "несколько владельцев камеры: " + ", ".join(names)}
        return active[0] if active else max(candidates, key=lambda x: x["ts"], default=None)

    def view(self, key: CameraKey) -> dict | None:
        with self._lock:
            return self._lookup(key)

    def devices(self, driver: str) -> list[dict]:
        with self._lock:
            return [
                deepcopy(row["device"])
                for key in self._rows
                if key[0] == driver and (row := self._lookup(key)) and fresh(row)
            ]
