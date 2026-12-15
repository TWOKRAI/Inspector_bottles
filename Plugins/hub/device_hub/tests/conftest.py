"""Фикстуры тестов плагина device_hub."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from multiprocess_framework.modules.message_module import MessageContractRegistry
from Services.device_hub.registry.entry import DeviceEntry
from Services.robot_comm.server.sim_core import RobotSimCore
from Services.robot_comm.testing.fake_transport import FakeRobotTransport


# ------------------------------------------------------------------ #
# Фейковый PluginContext (по образцу robot_io)
# ------------------------------------------------------------------ #


class FakeWorkerManager:
    """Менеджер воркеров: запоминает созданных, но не запускает реально."""

    def __init__(self) -> None:
        self.workers: dict[str, Any] = {}

    def create_worker(self, name: str, fn: Any, cfg: Any = None, auto_start: bool = False) -> bool:
        """Запомнить воркер; НЕ стартуем (тесты вызывают fn руками).

        Возвращает False если имя занято (как реальный WorkerManager).
        """
        if name in self.workers:
            return False
        self.workers[name] = {"fn": fn, "cfg": cfg, "auto_start": auto_start}
        return True

    def stop_worker(self, name: str) -> bool:
        """Остановить воркер (оставить в реестре — как реальный stop_worker)."""
        return name in self.workers

    def remove_worker(self, name: str, timeout: float = 5.0) -> bool:
        """Остановить и УДАЛИТЬ воркер из реестра (освобождает имя)."""
        return self.workers.pop(name, None) is not None


def _stop_protected_info(name: str) -> dict:
    """Ответ ``get_command_info`` двойника: у любой команды метка стоп-класса ``preempts="device_io"``."""
    return {"metadata": {"preempts": "device_io"}}


class _StopProtectedExecutors:
    """Менеджер исполнителей двойника: ``device_io`` с меткой паузы и запасом рабочих (WARNING о нехватке молчит).

    Плагин проверяет защиту СТОП в ``start()`` (F1a-доводка п.1); тесты, зовущие ``start(ctx)`` на ``MagicMock``-
    контексте, без этого двойника получили бы чужую причину неготовности «СТОП не защищён».
    """

    def __init__(self) -> None:
        self.device_io = SimpleNamespace(held=False)  # приём открыт: immediate-команды проходят

    def describe(self) -> dict:
        # как у настоящего ExecutorManager.describe(): метка и held рядом с max_workers
        return {"executors": {"device_io": {"max_workers": 64, "preempt_on_pause": True, "held": False}}}

    def preempt_on_pause(self) -> list:
        return [self.device_io]

    def get(self, name: str) -> Any:
        return self.device_io if name == "device_io" else None


def make_ctx(
    config: dict | None = None,
    *,
    state_proxy: Any = None,
    tmp_registry: Path | None = None,
) -> MagicMock:
    """Создать фейковый PluginContext.

    Args:
        config:       Конфиг плагина (dict, как из topology YAML).
        state_proxy:  MagicMock или реальный (для проверки merge).
        tmp_registry: Путь к tmp-файлу реестра (для override registry_path).
    """
    ctx = MagicMock()
    cfg = config or {}
    if tmp_registry is not None:
        cfg["registry_path"] = str(tmp_registry)
    ctx.config = cfg
    ctx.registers = None  # локальный register
    ctx.state_proxy = state_proxy or MagicMock()
    ctx.worker_manager = FakeWorkerManager()
    ctx.router_manager = MagicMock()
    ctx.process_name = "devices"
    ctx.log_info = MagicMock()
    ctx.log_error = MagicMock()
    ctx.command_manager = MagicMock()  # тесты зовут reset_mock() и смотрят вызовы регистрации
    ctx.command_manager.get_command_info.side_effect = _stop_protected_info
    ctx.services = MagicMock()
    ctx.services.contract_registry = MessageContractRegistry()
    ctx.services.executor_manager = _StopProtectedExecutors()
    return ctx


@pytest.fixture(autouse=True)
def _close_plugin_scope(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """После теста — ``plugin.shutdown(ctx)`` каждого плагина, у которого тест звал ``configure``.

    ``configure`` открывает корень области потоков ``device_hub`` (T5.3a); без ``shutdown`` каждый тест оставил бы
    незакрытый корень (G3). Повторный ``shutdown`` (тест уже звал его сам) — без действия.
    """
    from Plugins.hub.device_hub.plugin import DeviceHubPlugin

    configured: list[tuple[DeviceHubPlugin, Any]] = []
    real_configure = DeviceHubPlugin.configure

    def configure(self: DeviceHubPlugin, ctx: Any) -> None:
        configured.append((self, ctx))
        real_configure(self, ctx)

    monkeypatch.setattr(DeviceHubPlugin, "configure", configure)
    yield
    errors: list[Exception] = []
    for plugin, ctx in reversed(configured):
        try:
            plugin.shutdown(ctx)
        except Exception as exc:  # все плагины получают shutdown; первая ошибка падает после цикла
            errors.append(exc)
    if errors:
        raise errors[0]


@pytest.fixture
def sim_core() -> RobotSimCore:
    return RobotSimCore()


@pytest.fixture
def fake_transport(sim_core: RobotSimCore) -> FakeRobotTransport:
    return FakeRobotTransport(sim_core)


@pytest.fixture
def robot_entry() -> DeviceEntry:
    """Запись реестра для робота (tcp)."""
    return DeviceEntry(
        id="robot_main",
        name="Робот Delta",
        kind="robot",
        protocol="delta_universal3",
        transport={"type": "tcp", "host": "192.168.1.7", "port": 502, "unit_id": 2},
        params={"word_order": "little", "feed_poll_s": 0.05, "telemetry_interval_s": 0.5},
    )


@pytest.fixture
def vfd_entry() -> DeviceEntry:
    """Запись реестра для ПЧ (bridge через robot_main)."""
    return DeviceEntry(
        id="vfd_belt",
        name="ПЧ лента",
        kind="vfd",
        protocol="gd20_bridge",
        transport={"type": "bridge", "bridge": "robot_main"},
        params={"freq_max_hz": 50.0, "default_freq_hz": 10.0, "poll_interval_s": 0.5},
    )


@pytest.fixture
def stop_event() -> threading.Event:
    """Stop-event для воркеров."""
    return threading.Event()


@pytest.fixture
def pause_event() -> threading.Event:
    """Pause-event для воркеров (не выставлен)."""
    return threading.Event()
