"""Read-only camera state. The hub never creates a camera port or acquires its SDK."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.registry.entry import camera_key

type CameraKey = tuple[str, str, str]
type OwnerView = Callable[[CameraKey], dict | None]
NO_OWNER = "камера не открыта процессом захвата; хаб камерой не владеет"


def fresh(snapshot: dict) -> bool:
    ts = snapshot.get("ts")
    return type(ts) in (float, int) and 0 <= time.time() - ts <= 10


def camera_error(owner: dict | None) -> str:
    if not owner:
        return NO_OWNER
    if owner.get("conflict"):
        return owner["conflict"]
    if not fresh(owner):
        return "устарели данные владельца камеры"
    if owner.get("device_held") is not True or owner.get("state") not in ("armed", "grabbing"):
        return f"камерой владеет процесс {owner['process']}, состояние {owner.get('state')}"
    return ""


class CameraMirrorDriver(BaseDeviceDriver):
    """Connect/disconnect only enable or disable this observer."""

    kind = "camera"

    def __init__(self, entry, protocol=None, *, owner_view: OwnerView | None = None, **kwargs: Any):
        super().__init__(entry, protocol, **kwargs)
        self._key = camera_key(self.kind, entry.params)
        self._view = owner_view
        self._watching = False
        self.last_error = ""

    def matches_identity(self, params: dict) -> bool:
        return bool(
            self._key and self._key == camera_key(self.kind, self.entry.params) == camera_key(self.kind, params)
        )

    def _owner(self) -> dict | None:
        if self._view and self._key and self.matches_identity(self.entry.params):
            return self._view(self._key)
        return None

    @property
    def is_connected(self) -> bool:
        return self._watching and not camera_error(self._owner())

    def connect(self) -> bool:
        self.last_error = camera_error(self._owner())
        self._watching = not self.last_error
        return self._watching

    def disconnect(self) -> None:
        self._watching = False

    def tick(self, stop_event=None) -> dict:
        owner = self._owner() or {}
        self.last_error = camera_error(owner)
        connected = self._watching and not self.last_error
        quality = "good" if connected else "bad"
        if owner and not owner.get("conflict") and not fresh(owner):
            quality = "stale"
        return self.snapshot(
            data={
                "owner": owner.get("process"),
                "plugin": owner.get("plugin"),
                "state": owner.get("state"),
                "owner_ts": owner.get("ts"),
                "owner_conflict": bool(owner.get("conflict")),
                "opened": connected,
                "serial": self._key[2] if self._key and self._key[1] == "serial" else "",
                "last_error": self.last_error,
            },
            quality=quality,
        )

    def call(self, op: str, args: dict) -> dict:
        return {"status": "error", "message": "хаб камерой не владеет, обратитесь в процесс захвата"}


class HikvisionMirrorDriver(CameraMirrorDriver):
    """Keep kind and serial of saved registry entries."""

    kind = "hikvision"
