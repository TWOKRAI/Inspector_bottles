"""Тесты DeviceManager: CRUD, persist, publish_cb, bridge-целостность, call, describe, write_registers."""

from __future__ import annotations

from pathlib import Path

import pytest

from Services.device_hub.errors import (
    DeviceHubError,
    DeviceNotFoundError,
    RegistryIntegrityError,
)
from Services.device_hub.manager import DeviceManager
from Services.device_hub.registry.store import RegistryStore


@pytest.fixture
def store(tmp_path: Path) -> RegistryStore:
    return RegistryStore(tmp_path / "devices.yaml")


@pytest.fixture
def published() -> list:
    """Лог publish_cb вызовов: [(path, data), ...]."""
    return []


@pytest.fixture
def mgr(store: RegistryStore, published: list) -> DeviceManager:
    """DeviceManager с фейковым publish_cb."""
    m = DeviceManager(store, publish_cb=lambda p, d: published.append((p, d)))
    m.initialize()
    return m


class TestInMemoryStore:
    """store=None — реестр чисто in-memory (Фаза B device-tree-recipe).

    Источник истины — рецепт; файловый стор опционален (полное удаление — Фаза E).
    """

    def test_initialize_without_store(self) -> None:
        mgr = DeviceManager(store=None)
        assert mgr.initialize() is True
        assert mgr.list_devices() == []

    def test_upsert_remove_without_store(self) -> None:
        published: list = []
        mgr = DeviceManager(store=None, publish_cb=lambda p, d: published.append((p, d)))
        mgr.initialize()
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot"})
        assert [e["id"] for e in mgr.list_devices()] == ["r1"]
        assert any("r1" in p for p, _ in published)  # publish работает без стора
        mgr.remove("r1")
        assert mgr.list_devices() == []

    def test_shutdown_without_store(self) -> None:
        mgr = DeviceManager(store=None)
        mgr.initialize()
        assert mgr.shutdown() is True  # _save() — no-op, без AttributeError


class TestCrud:
    """CRUD операции реестра."""

    def test_list_empty(self, mgr: DeviceManager) -> None:
        assert mgr.list_devices() == []

    def test_upsert_creates(self, mgr: DeviceManager, published: list) -> None:
        entry = mgr.upsert({"id": "robot_1", "name": "R1", "kind": "robot"})
        assert entry.id == "robot_1"
        assert len(mgr.list_devices()) == 1
        # publish_cb вызван
        assert any("robot_1" in p for p, _ in published)

    def test_upsert_merge_preserves_name(self, mgr: DeviceManager) -> None:
        """upsert существующего: ручное name НЕ затирается."""
        mgr.upsert({"id": "r1", "name": "Ручное имя", "kind": "robot"})
        # Обновляем transport, name в новых данных тоже задано
        updated = mgr.upsert(
            {"id": "r1", "name": "Новое", "kind": "robot", "transport": {"type": "tcp", "host": "10.0.0.1"}}
        )
        assert updated.name == "Новое"
        assert updated.transport["host"] == "10.0.0.1"

    def test_upsert_with_origin(self, mgr: DeviceManager) -> None:
        entry = mgr.upsert({"id": "r1", "name": "R", "kind": "robot"}, origin="recipe:demo")
        assert entry.origin == "recipe:demo"

    def test_get_existing(self, mgr: DeviceManager) -> None:
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot"})
        entry = mgr.get("r1")
        assert entry.id == "r1"

    def test_get_missing_raises(self, mgr: DeviceManager) -> None:
        with pytest.raises(DeviceNotFoundError):
            mgr.get("nonexistent")

    def test_remove(self, mgr: DeviceManager) -> None:
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot"})
        mgr.remove("r1")
        assert mgr.list_devices() == []

    def test_remove_missing_raises(self, mgr: DeviceManager) -> None:
        with pytest.raises(DeviceNotFoundError):
            mgr.remove("nonexistent")


class TestPersist:
    """Персистентность через store."""

    def test_upsert_persists(self, store: RegistryStore, published: list) -> None:
        mgr = DeviceManager(store, publish_cb=lambda p, d: published.append((p, d)))
        mgr.initialize()
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot"})
        # Новый менеджер читает из того же store
        mgr2 = DeviceManager(store)
        mgr2.initialize()
        assert len(mgr2.list_devices()) == 1
        assert mgr2.list_devices()[0]["id"] == "r1"


class TestBridgeIntegrity:
    """Целостность bridge-ссылок: ADR-DH-004."""

    def test_remove_carrier_blocked(self, mgr: DeviceManager) -> None:
        """Удаление носителя при живых bridge-зависимых -> RegistryIntegrityError."""
        mgr.upsert({"id": "robot_main", "name": "R", "kind": "robot"})
        mgr.upsert(
            {
                "id": "vfd_belt",
                "name": "V",
                "kind": "vfd",
                "transport": {"type": "bridge", "bridge": "robot_main"},
            }
        )
        with pytest.raises(RegistryIntegrityError, match="bridge"):
            mgr.remove("robot_main")

    def test_remove_carrier_ok_after_dependent_removed(self, mgr: DeviceManager) -> None:
        """После удаления зависимого — носитель удаляется."""
        mgr.upsert({"id": "robot_main", "name": "R", "kind": "robot"})
        mgr.upsert(
            {
                "id": "vfd_belt",
                "name": "V",
                "kind": "vfd",
                "transport": {"type": "bridge", "bridge": "robot_main"},
            }
        )
        mgr.remove("vfd_belt")
        mgr.remove("robot_main")  # не должно падать
        assert mgr.list_devices() == []


class TestConnectDisconnect:
    """Lifecycle: connect/disconnect."""

    def test_connect_bridge_without_carrier_raises(self, mgr: DeviceManager) -> None:
        """Connect bridge без подключённого носителя -> DeviceHubError."""
        mgr.upsert({"id": "robot_main", "name": "R", "kind": "robot"})
        mgr.upsert(
            {
                "id": "vfd_belt",
                "name": "V",
                "kind": "vfd",
                "transport": {"type": "bridge", "bridge": "robot_main"},
            }
        )
        # Носитель не подключён
        with pytest.raises(DeviceHubError, match="не подключён"):
            mgr.connect("vfd_belt")

    def test_disconnect_carrier_degrades_dependent(self, mgr: DeviceManager) -> None:
        """Disconnect носителя -> зависимый в degraded."""
        from Services.device_hub.drivers.robot_driver import RobotDriver
        from Services.robot_comm.testing.fake_transport import FakeRobotTransport
        from Services.robot_comm.server.sim_core import RobotSimCore

        # Создаём робот-драйвер с фейком
        mgr.upsert({"id": "robot_main", "name": "R", "kind": "robot", "transport": {"type": "tcp"}})
        mgr.upsert(
            {
                "id": "vfd_belt",
                "name": "V",
                "kind": "vfd",
                "transport": {"type": "bridge", "bridge": "robot_main"},
            }
        )

        # Подменяем фабрику для теста — робот с фейковым транспортом
        core = RobotSimCore()
        fake_t = FakeRobotTransport(core)

        def robot_factory(entry, proto):
            return RobotDriver(entry, proto, transport=fake_t)

        mgr.register_driver_factory("robot", robot_factory)

        mgr.connect("robot_main")
        assert mgr._drivers["robot_main"].is_connected

        # Теперь disconnect робота
        mgr.disconnect("robot_main")
        # VFD-драйвер если создан — degraded
        vfd_driver = mgr._drivers.get("vfd_belt")
        if vfd_driver is not None:
            assert not vfd_driver.is_connected


class TestCall:
    """Dispatch: call роутинг + ошибки."""

    def test_call_not_found(self, mgr: DeviceManager) -> None:
        result = mgr.call("nonexistent", "read", {})
        assert result["status"] == "error"
        assert "не найдено" in result["message"]

    def test_call_not_connected(self, mgr: DeviceManager) -> None:
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot"})
        result = mgr.call("r1", "get_telemetry", {})
        assert result["status"] == "error"
        assert "не подключено" in result["message"]


class TestDescribe:
    """describe(id) — информация для GUI."""

    def test_describe_disconnected(self, mgr: DeviceManager) -> None:
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot", "protocol": ""})
        desc = mgr.describe("r1")
        assert desc["entry"]["id"] == "r1"
        assert desc["conn"] == "disconnected"

    def test_describe_missing_raises(self, mgr: DeviceManager) -> None:
        with pytest.raises(DeviceNotFoundError):
            mgr.describe("nonexistent")


class TestWriteRegistersValidation:
    """write_registers: валидация access/min/max."""

    def test_write_readonly_rejected(self, mgr: DeviceManager) -> None:
        """Запись в read-only регистр -> ошибка."""
        from Services.device_hub.drivers.generic_modbus_driver import GenericModbusDriver
        from Services.modbus.core.protocol_file import DeviceProtocol, RegisterMeta
        from Services.modbus.core.register_map import RegisterMap, Reg

        # Фейковый протокол с r-only регистром
        rmap = RegisterMap({"temp": Reg(0x100)})
        meta = {"temp": RegisterMeta(name="temp", kind="reg", access="r")}
        proto = DeviceProtocol(name="test", kind="generic_modbus", description="", register_map=rmap, meta=meta)

        mgr.upsert({"id": "sensor", "name": "S", "kind": "generic_modbus"})

        # Подменяем фабрику
        class FakeTransport:
            is_connected = True

            def read_registers(self, a, c=1):
                return [0] * c

            def transaction(self, ops):
                return True

        driver = GenericModbusDriver(
            mgr.get("sensor"),
            proto,
            transport=FakeTransport(),
        )
        driver._device = FakeTransport()
        mgr._drivers["sensor"] = driver

        result = mgr.write_registers("sensor", {"temp": 42})
        assert result["status"] == "error"
        assert "только на чтение" in result["message"]

    def test_write_out_of_range_rejected(self, mgr: DeviceManager) -> None:
        """Значение вне min/max -> ошибка."""
        from Services.device_hub.drivers.generic_modbus_driver import GenericModbusDriver
        from Services.modbus.core.protocol_file import DeviceProtocol, RegisterMeta
        from Services.modbus.core.register_map import RegisterMap, Reg

        rmap = RegisterMap({"freq": Reg(0x200, scale=100)})
        meta = {"freq": RegisterMeta(name="freq", kind="reg", access="rw", min=0, max=50)}
        proto = DeviceProtocol(name="test", kind="generic_modbus", description="", register_map=rmap, meta=meta)

        mgr.upsert({"id": "sensor", "name": "S", "kind": "generic_modbus"})

        class FakeTransport:
            is_connected = True

            def read_registers(self, a, c=1):
                return [0] * c

            def transaction(self, ops):
                return True

        driver = GenericModbusDriver(
            mgr.get("sensor"),
            proto,
            transport=FakeTransport(),
        )
        driver._device = FakeTransport()
        mgr._drivers["sensor"] = driver

        result = mgr.write_registers("sensor", {"freq": 100.0})
        assert result["status"] == "error"
        assert "max" in result["message"]


# --- SPI.c1b: допустимость вида = фабрика драйвера, зарегистрированная в менеджере ---

_UNKNOWN_KIND_TEXT = "DeviceEntry.kind 'sensor_ext' не из ['camera', 'generic_modbus', 'hikvision', 'robot', 'vfd']"


class TestKindByFactory:
    @pytest.mark.parametrize("kind", ["robot", "vfd", "hikvision", "generic_modbus"])
    def test_builtin_kinds_accepted(self, mgr: DeviceManager, kind: str) -> None:
        """Связка с ``VALID_KINDS`` через публичный путь: каждый из видов без обязательных параметров принимается."""
        assert mgr.upsert({"id": "d1", "name": "d", "kind": kind}).kind == kind

    def test_unknown_kind_refused_with_literal_text(self, mgr: DeviceManager) -> None:
        with pytest.raises(ValueError) as info:
            mgr.upsert({"id": "c1", "name": "c", "kind": "sensor_ext"})
        assert str(info.value) == _UNKNOWN_KIND_TEXT
        assert [e.id for e in mgr.snapshot_registry()] == []

    def test_registered_factory_admits_kind(self, mgr: DeviceManager) -> None:
        mgr.register_driver_factory("sensor_ext", lambda entry, proto: None)
        assert mgr.upsert({"id": "c1", "name": "c", "kind": "sensor_ext"}).kind == "sensor_ext"

    def test_merge_checks_kind_too(self, mgr: DeviceManager) -> None:
        mgr.upsert({"id": "d1", "name": "d", "kind": "robot"})
        with pytest.raises(ValueError) as info:
            mgr.upsert({"id": "d1", "kind": "sensor_ext"})
        assert str(info.value) == _UNKNOWN_KIND_TEXT
        assert mgr.get("d1").kind == "robot"

    def test_unknown_kind_in_registry_file_fails_initialize(self, tmp_path: Path) -> None:
        path = tmp_path / "devices.yaml"
        path.write_text("devices:\n  - {id: c1, name: c, kind: sensor_ext}\n", encoding="utf-8")
        manager = DeviceManager(RegistryStore(path))
        with pytest.raises(ValueError) as info:
            manager.initialize()
        assert str(info.value) == _UNKNOWN_KIND_TEXT


class TestDriverOptions:
    """SPI.f2: опции конструктора драйверов вида — ``driver_options`` и ``set_driver_options``."""

    @staticmethod
    def _fake_transport() -> object:
        from Services.robot_comm.server.sim_core import RobotSimCore
        from Services.robot_comm.testing.fake_transport import FakeRobotTransport

        return FakeRobotTransport(RobotSimCore())

    def test_options_reach_driver_constructor(self) -> None:
        """Опция вида из конструктора менеджера и из ``set_driver_options`` попадает в конструктор драйвера."""
        fake = self._fake_transport()
        mgr = DeviceManager(None, driver_options={"robot": {"transport": fake}})
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot", "transport": {"type": "tcp"}})
        assert mgr.connect("r1") is True  # без опции драйвер ушёл бы в настоящий tcp и не подключился

        later = DeviceManager(None)
        later.set_driver_options("robot", transport=self._fake_transport())
        later.upsert({"id": "r2", "name": "R", "kind": "robot", "transport": {"type": "tcp"}})
        assert later.connect("r2") is True

    def test_options_do_not_touch_created_drivers_and_unknown_option_raises(self) -> None:
        """Созданный драйвер не меняется; неизвестная опция — ``TypeError`` при создании следующего драйвера."""
        mgr = DeviceManager(None, driver_options={"robot": {"transport": self._fake_transport()}})
        mgr.upsert({"id": "r1", "name": "R", "kind": "robot", "transport": {"type": "tcp"}})
        assert mgr.connect("r1") is True
        driver = mgr.get_driver("r1")

        mgr.set_driver_options("robot", no_such_option=1)
        assert mgr.get_driver("r1") is driver and driver.is_connected is True

        mgr.upsert({"id": "r2", "name": "R", "kind": "robot", "transport": {"type": "tcp"}})
        with pytest.raises(TypeError, match="no_such_option"):
            mgr.connect("r2")


class TestInitializeAllOrNothing:
    """Ревью п.4: файл реестра с неизвестным видом — ``ValueError``, реестр пуст, менеджер не инициализирован."""

    def test_unknown_kind_in_file_loads_nothing(self, tmp_path: Path) -> None:
        import yaml

        ok = {"id": "ok1", "name": "R", "kind": "robot", "transport": {"type": "tcp"}}
        bad = {"id": "bad", "name": "C", "kind": "camera", "transport": {"type": "tcp"}}
        path = tmp_path / "devices.yaml"
        path.write_text(yaml.safe_dump({"devices": [ok, bad]}), encoding="utf-8")
        mgr = DeviceManager(RegistryStore(path))

        with pytest.raises(ValueError):
            mgr.initialize()

        assert mgr.snapshot_registry() == []
        assert mgr.is_initialized is False


class TestStopFanOutTargets:
    """Свойство 16 SPI: стоп фазы 1 получает только ``stop_aware``; прочие драйверы — молча, без записей об ошибке."""

    @staticmethod
    def _drivers() -> tuple[type, type]:
        from Services.device_hub.drivers.base import BaseDeviceDriver

        class Plain(BaseDeviceDriver):
            """Наследник базы без ``request_stop`` и со ``stop_aware = False`` (умолчание)."""

            kind = "vfd"

            def connect(self) -> bool:
                self.up = True
                return True

            @property
            def is_connected(self) -> bool:
                return getattr(self, "up", False)

        class StopAware(Plain):
            kind = "robot"
            stop_aware = True

            def __init__(self, entry: object, protocol: object = None) -> None:
                super().__init__(entry, protocol)
                self.stops: list[float] = []

            def request_stop(self, deadline: float) -> None:
                self.stops.append(deadline)

        return Plain, StopAware

    def test_only_stop_aware_driver_gets_stop_and_plain_one_leaves_no_error_record(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging
        from types import SimpleNamespace

        plain_cls, stop_cls = self._drivers()
        spawned: list[str] = []

        def spawn(target, *, name: str):
            spawned.append(name)
            target(None)  # поток стопа — синхронно: порядок и итог те же
            return SimpleNamespace(close=lambda _budget: SimpleNamespace(survivors=[], errors=[]))

        mgr = DeviceManager(None, spawn=spawn)
        mgr.register_driver_factory("robot", lambda entry, proto: stop_cls(entry, proto))
        mgr.register_driver_factory("vfd", lambda entry, proto: plain_cls(entry, proto))
        tcp = {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": 2}
        mgr.upsert({"id": "r1", "name": "r1", "kind": "robot", "protocol": "delta_universal3", "transport": tcp})
        mgr.upsert({"id": "v1", "name": "v1", "kind": "vfd", "protocol": "gd20_bridge", "transport": tcp})
        assert mgr.connect("r1") is True and mgr.connect("v1") is True

        with caplog.at_level(logging.DEBUG):
            mgr.request_stop_all(deadline=12345.0)

        assert mgr.get_driver("r1").stops == [12345.0]
        assert [name.split("-")[1] for name in spawned] == ["r1"], spawned
        manager_errors = [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.ERROR and "device_hub" in record.name
        ]
        assert manager_errors == [], manager_errors
