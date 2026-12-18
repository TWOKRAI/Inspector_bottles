"""DeviceEntry -- запись реестра устройств (Р2 плана device-hub).

Dataclass + Dict-at-Boundary (НЕ SchemaBase — доменная сущность Services-слоя).
Валидация id (slug: [a-z0-9_]+) и transport.type при создании; допустимость kind проверяет ``DeviceManager``
(вид допустим, если для него зарегистрирована фабрика драйвера, SPI.c1b).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Встроенные виды = фабрики ``DeviceManager`` по умолчанию. Заморожено (SPI.c1b): допустимость вида решает менеджер
# по зарегистрированным фабрикам драйверов; новый вид — ``register_driver_factory``, не правка этого множества.
VALID_KINDS: frozenset[str] = frozenset({"robot", "vfd", "camera", "hikvision", "generic_modbus"})


def camera_key(kind: str, params: dict) -> tuple[str, str, str] | None:
    """Canonical driver and identity. Legacy Hikvision entries only carry a serial."""
    if kind == "hikvision":
        serial = params.get("serial")
        return ("mvs", "serial", serial) if isinstance(serial, str) and serial.strip() else None
    identity = params.get("identity")
    driver = params.get("driver")
    if kind != "camera" or not isinstance(identity, dict) or not isinstance(driver, str) or not driver.strip():
        return None
    key, value = identity.get("kind"), identity.get("value")
    if key not in ("serial", "ip", "url", "index") or not isinstance(value, str) or not value.strip():
        return None
    return driver, key, value


# Допустимые типы транспорта
VALID_TRANSPORT_TYPES: frozenset[str] = frozenset({"tcp", "rtu", "bridge"})

# Паттерн slug: только строчные латинские + цифры + подчёркивание
_ID_RE = re.compile(r"^[a-z0-9_]+$")


@dataclass
class DeviceEntry:
    """Запись реестра устройств.

    Attributes:
        id:           Уникальный slug (``[a-z0-9_]+``).
        name:         Человекочитаемое имя для GUI.
        kind:         Тип устройства: ``robot`` | ``vfd`` | ``camera`` | ``hikvision`` | ``generic_modbus``.
        protocol:     Имя протокола без .yaml; пустая строка для hikvision.
        transport:    Параметры транспорта: ``{type: tcp|rtu|bridge, ...}``.
        params:       Kind-специфичные параметры.
        enabled:      Включено ли устройство.
        auto_connect: Автоподключение при старте процесса devices.
        origin:       Источник записи: ``manual`` | ``recipe:<slug>``.
    """

    id: str
    name: str
    kind: str
    protocol: str = ""
    transport: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    enabled: bool = True
    auto_connect: bool = False
    origin: str = "manual"

    def __post_init__(self) -> None:
        """Валидация полей при создании."""
        self._validate()

    def _validate(self) -> None:
        """Проверить id/transport.type (синтаксис записи; допустимость kind — у ``DeviceManager``)."""
        if not isinstance(self.id, str) or not _ID_RE.match(self.id):
            raise ValueError(f"DeviceEntry.id должен быть slug [a-z0-9_]+, получено: {self.id!r}")
        if not isinstance(self.params, dict) or not isinstance(self.transport, dict):
            raise ValueError(f"{self.id}: поля params и transport должны быть словарями")
        if self.kind == "camera" and (self.transport or not camera_key(self.kind, self.params)):
            raise ValueError(f"{self.id}: camera requires params.driver, params.identity and empty transport")
        t_type = self.transport.get("type", "")
        if t_type and t_type not in VALID_TRANSPORT_TYPES:
            raise ValueError(f"DeviceEntry.transport.type {t_type!r} не из {sorted(VALID_TRANSPORT_TYPES)}")

    # ------------------------------------------------------------------ #
    # Dict at Boundary
    # ------------------------------------------------------------------ #

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать в dict."""
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "protocol": self.protocol,
            "transport": dict(self.transport),
            "params": dict(self.params),
            "enabled": self.enabled,
            "auto_connect": self.auto_connect,
            "origin": self.origin,
        }

    @staticmethod
    def recipe_settings(raw: dict[str, Any]) -> dict[str, Any]:
        """Полная запись рецепта сбрасывает отсутствующие настройки. Частичный upsert оставляет их."""
        for field_name in ("enabled", "auto_connect"):
            if field_name in raw and type(raw[field_name]) is not bool:
                raise ValueError(f"{field_name}: ожидается логическое значение")
        for field_name in ("name", "kind", "protocol"):
            if field_name in raw and not isinstance(raw[field_name], str):
                raise ValueError(f"{field_name}: ожидается строка")
        return {"params": {}, "transport": {}, **raw}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeviceEntry":
        """Создать из dict, игнорируя посторонние ключи."""
        known = set(cls.__dataclass_fields__)
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)
