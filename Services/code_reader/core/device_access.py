"""Одна граница владения handle для общего ядра и прежнего потока считывателя."""

from __future__ import annotations

from typing import Any

from Services.camera_device.interface import DeviceInfo
from Services.camera_device.ownership import DeviceClaim
from Services.code_reader.sdk.api import MvCodeReaderApi


class ReaderAccess:
    def __init__(self, api: Any, claim: DeviceClaim | None) -> None:
        self.api = api
        self.claim = claim or (DeviceClaim() if isinstance(api, MvCodeReaderApi) else None)

    def open(self, entry: Any) -> Any:
        if self.claim is not None:
            self.claim.acquire(DeviceInfo(entry.serial, entry.model, entry.ip))
        try:
            return self.api.open(entry)
        except BaseException:
            if self.claim is not None:
                self.claim.release()
            raise

    def close(self, handle: Any) -> None:
        try:
            self.api.close(handle)
        finally:
            if self.claim is not None:
                self.claim.release()
