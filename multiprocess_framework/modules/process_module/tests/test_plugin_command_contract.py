# -*- coding: utf-8 -*-
"""F8f (слепой RED): ключ ``contract`` хука ``command_options`` доезжает до реестра контрактов.

Purpose:
    Плагин объявляет Pydantic-модель параметров команды (``command_options -> {"contract": PumpStart}``);
    модель ставится в реестр контрактов процесса (``services.contract_registry``, создаётся плагином лениво,
    пока ``router_manager`` есть) и читается ``introspect.capabilities`` как ``params_schema``
    (Д1–Д2 DESIGN F8f ред. 2). Повтор той же модели — тихий no-op; иная модель на занятом ключе реестра —
    ``ValueError`` до регистрации команды. Занятое имя команды — ERROR «уже зарегистрирована», контракт не
    ставится, броска нет. Реестра нет (router_manager=None) — ОДИН WARNING на плагин с именами команд,
    команды регистрируются как прежде. Контракт едет с ``params_in_data=True``: warn-мидлвар сверяет
    ``message["data"]``, не конверт (Д3). Запрет ``run_locked_commands`` (TRAPS) не трогаем — тест только
    наблюдает отказ ``error: "running"`` и наличие контракта рядом.

Public API:
    Тесты ``test_*`` запускаются через pytest. Импорты из этого модуля не требуются.

Stability: lite
"""

from __future__ import annotations

import re
import threading
from typing import Any

import pytest
from pydantic import BaseModel

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.message_module import MessageContractRegistry
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.plugins.base import PluginContext, ProcessModulePlugin
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from multiprocess_framework.modules.router_module.core.router_manager import RouterManager

__all__: list[str] = []


# ---------------------------------------------------------------------------
# Модели параметров и плагины-двойники
# ---------------------------------------------------------------------------


class PumpStart(BaseModel):
    """Параметры команды ``pump_start``: обязательная скорость."""

    speed: float


class OtherParams(BaseModel):
    """Иная модель — для конфликта на занятом ключе реестра."""

    ratio: float


class _Pump(ProcessModulePlugin):
    """Плагин с командой ``pump_start`` и контрактом ``PumpStart`` (ACCEPTANCE F8f)."""

    name = "pump"
    category = "processing"
    commands = {"pump_start": "cmd_pump_start"}

    def configure(self, ctx: PluginContext) -> None: ...

    def process(self, items):
        return items

    def cmd_pump_start(self, data: dict) -> dict:
        return {"status": "ok", "started": True}

    def command_options(self, command_name: str) -> Any:
        return {"contract": PumpStart}


class _PumpOther(ProcessModulePlugin):
    """Второй плагин на то же имя команды, с иной моделью контракта."""

    name = "pump2"
    category = "processing"
    commands = {"pump_start": "cmd_pump_start"}

    def configure(self, ctx: PluginContext) -> None: ...

    def process(self, items):
        return items

    def cmd_pump_start(self, data: dict) -> dict:
        return {"status": "ok", "started": True}

    def command_options(self, command_name: str) -> Any:
        return {"contract": OtherParams}


class _PumpTwoCommands(ProcessModulePlugin):
    """Плагин с ДВУМЯ командами с контрактом — для счёта WARNING «нет реестра» (на плагин, не на команду)."""

    name = "pump"
    category = "processing"
    commands = {"pump_start": "cmd_pump_start", "pump_stop": "cmd_pump_stop"}

    def configure(self, ctx: PluginContext) -> None: ...

    def process(self, items):
        return items

    def cmd_pump_start(self, data: dict) -> dict:
        return {"status": "ok", "started": True}

    def cmd_pump_stop(self, data: dict) -> dict:
        return {"status": "ok", "stopped": True}

    def command_options(self, command_name: str) -> Any:
        return {"contract": PumpStart}


class _Services(MockProcessServices):
    """MockProcessServices плюс приватные делегаты ``_log_*`` — их зовёт ``BuiltinCommands``."""

    def _log_debug(self, msg: str, **kwargs: Any) -> None:
        self.log_debug(msg, **kwargs)

    def _log_info(self, msg: str, **kwargs: Any) -> None:
        self.log_info(msg, **kwargs)

    def _log_warning(self, msg: str, **kwargs: Any) -> None:
        self.log_warning(msg, **kwargs)

    def _log_error(self, msg: str, **kwargs: Any) -> None:
        self.log_error(msg, **kwargs)


# ---------------------------------------------------------------------------
# Двойники контекста/менеджера команд (форме — как в test_plugin_command_options.py)
# ---------------------------------------------------------------------------


class _Log:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def of(self, level: str) -> list[str]:
        return [text for lvl, text in self.records if lvl == level]


class _Ctx:
    """Контекст плагина без ``services``: менеджер команд и ``log_*`` в одну запись."""

    def __init__(self, command_manager: Any, log: _Log) -> None:
        self.command_manager = command_manager
        for level in ("debug", "info", "warning", "error"):
            setattr(self, f"log_{level}", lambda msg, *_a, _l=level.upper(), **_k: log.records.append((_l, str(msg))))


class _RecordingCM:
    """Двойник с сигнатурой ``CommandManager.register_command``: пишет ``(args, kwargs)``."""

    def __init__(self, result: Any = True, taken: set[str] | None = None) -> None:
        self.calls: list[tuple[tuple, dict]] = []
        self.result = result
        self.taken = set(taken or ())

    def register_command(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return self.result if kwargs.get("executor") else True

    def get_command_info(self, name: str) -> dict | None:
        return {"name": name} if name in self.taken else None


# ---------------------------------------------------------------------------
# Хелперы
# ---------------------------------------------------------------------------


def _ctx(services: Any, config: dict | None = None, plugin_name: str | None = None) -> PluginContext:
    """Настоящий PluginContext над services — как делает GenericProcess (ACCEPTANCE F8f)."""
    return PluginContext(services=services, config=config or {}, plugin_name=plugin_name)


def _warnings(services: MockProcessServices) -> list[str]:
    return [str(rec["msg"]) for rec in services.logs if rec["level"] == "WARNING"]


def _errors(services: MockProcessServices) -> list[str]:
    return [str(rec["msg"]) for rec in services.logs if rec["level"] == "ERROR"]


def _params_schema_of_command(reply: dict, name: str) -> Any:
    """``params_schema`` команды ``name`` из ответа ``introspect.capabilities`` (или None)."""
    for entry in reply.get("commands", []):
        if entry.get("name") == name:
            return entry.get("params_schema")
    return None


#: Литерал отказа запертой команды (``plugins/base.py _run_guarded``; TRAPS — механизм не трогаем).
RUN_REFUSAL = {"status": "error", "error": "running", "message": "сначала ОСТАНОВИТЬ"}


# ---------------------------------------------------------------------------
# 1. Контракт доезжает до introspect.capabilities (Д1 -> Д2)
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_contract_reaches_capabilities_params_schema() -> None:
    """Плагин с ``contract: PumpStart`` -> ``introspect.capabilities`` отдаёт params_schema скорости.

    Реестр подложен заранее (уже создан): плагин обязан писать в него, а capabilities (Д2) — читать
    из него. Форма — дословно ``params_schema_of``: тип — ``__name__``, обязательность — булево.
    """
    services = _Services(name="f8f_caps_probe", router_manager=object())
    cm = CommandManager("f8f_caps_cm")
    cm.initialize()
    services.command_manager = cm
    services.contract_registry = MessageContractRegistry()
    try:
        plugin = _Pump()
        plugin._do_configure(_ctx(services, plugin_name=plugin.name))
        BuiltinCommands(services)._register_introspect_commands()

        reply = cm.handle_command({"command": "introspect.capabilities", "data": {}})
        assert reply["success"] is True, reply
        assert _params_schema_of_command(reply, "pump_start") == [{"name": "speed", "type": "float", "required": True}]
    finally:
        cm.shutdown()


# ---------------------------------------------------------------------------
# 2. Настоящий процесс: ленивое создание реестра плагином до BuiltinCommands.register()
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_real_process_params_schema() -> None:
    """Настоящий ProcessModule: на configure реестра НЕТ, плагин создаёт его сам (Д1).

    Порядок — дословно ACCEPTANCE: ``plugin._do_configure(ctx)`` ДО ``BuiltinCommands(process).register()``
    (то, что делает ``run()``). Реестр появляется только если плагин создаёт его лениво — поздняя
    проводка ``_register_message_guards`` подхватывает тот же объект.
    """
    from multiprocess_framework.modules.process_module.core.process_module import ProcessModule

    process = ProcessModule(name="f8f_real_probe", config={})
    process.initialize()
    try:
        assert getattr(process, "contract_registry", None) is None, (
            "стенд сломан: реестр появился до configure плагина — ленивое создание проверять нечем"
        )
        plugin = _Pump()
        plugin._do_configure(_ctx(process, plugin_name=plugin.name))
        BuiltinCommands(process).register()

        reply = process.command_manager.handle_command({"command": "introspect.capabilities", "data": {}})
        assert reply["success"] is True, reply
        assert _params_schema_of_command(reply, "pump_start") == [{"name": "speed", "type": "float", "required": True}]
    finally:
        process.shutdown()


# ---------------------------------------------------------------------------
# 3. Нет реестра: ОДИН WARNING на плагин (не на команду), команды живы
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_no_registry_warns_once_command_works() -> None:
    """``router_manager=None`` -> реестр создать нечем: ровно один WARNING на ПЛАГИН с именами ОБЕИХ команд.

    Команды регистрируются как прежде (Д1: «команд не лишаем») — деградация озвучена один раз,
    а не на каждую команду.
    """
    services = _Services(name="f8f_noreg_probe", router_manager=None)
    plugin = _PumpTwoCommands()
    plugin._do_configure(_ctx(services, plugin_name=plugin.name))

    warnings = _warnings(services)
    assert len(warnings) == 1, warnings
    assert plugin.name in warnings[0], warnings[0]
    assert "pump_start" in warnings[0] and "pump_stop" in warnings[0], warnings[0]
    assert set(services.command_manager.commands) == {"pump_start", "pump_stop"}


# ---------------------------------------------------------------------------
# 4. Повтор той же модели — no-op без броска (у реестра повтор без override бросает)
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_same_model_twice_ok() -> None:
    """Ключ реестра занят ТОЙ ЖЕ моделью (и ``params_in_data`` истинно) -> ``register`` НЕ зовётся.

    Объект контракта остаётся прежним (повторная регистрация упала бы ValueError'ом реестра),
    ERROR нет (Д1).
    """
    services = _Services(name="f8f_same_probe", router_manager=object())
    registry = MessageContractRegistry()
    original = registry.register("pump_start", PumpStart, params_in_data=True)
    services.contract_registry = registry

    plugin = _Pump()
    plugin._do_configure(_ctx(services, plugin_name=plugin.name))

    assert registry.get("pump_start") is original
    assert registry.get("pump_start").params_in_data is True
    assert _errors(services) == [], _errors(services)


# ---------------------------------------------------------------------------
# 5. Иная модель на занятом ключе реестра — ValueError ДО register_command
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_other_model_conflict_raises() -> None:
    """Ключ реестра занят иной моделью -> ValueError с точным текстом; команда НЕ зарегистрирована (Д1)."""
    services = _Services(name="f8f_conflict_probe", router_manager=object())
    registry = MessageContractRegistry()
    registry.register("pump_start", OtherParams, params_in_data=True)
    services.contract_registry = registry

    plugin = _Pump()
    expected = "Plugin 'pump': контракт команды 'pump_start' уже занят другой моделью (OtherParams != PumpStart)"
    with pytest.raises(ValueError, match=re.escape(expected)):
        plugin._do_configure(_ctx(services, plugin_name=plugin.name))

    assert "pump_start" not in services.command_manager.commands, (
        "команда зарегистрирована, хотя конфликт контракта обязан бросить ДО register_command"
    )


# ---------------------------------------------------------------------------
# 6. Ключ contract вынимается из опций и НЕ едет в register_command
# ---------------------------------------------------------------------------


def test_contract_key_not_passed_to_register_command() -> None:
    """``contract`` вынут до вызова: ``register_command(имя, метод)`` — два позиционных, kwargs пусты (Д1).

    На двойнике ``_RecordingCM``: настоящий ``CommandManager.register_command`` имеет ``**kwargs`` и
    проглотил бы ``contract``. ``_Ctx`` не имеет ``services`` — читается ``getattr(ctx, "services", None)``.
    """
    log = _Log()
    cm = _RecordingCM()
    plugin = _Pump()
    plugin._auto_register_commands(_Ctx(cm, log))

    assert cm.calls == [(("pump_start", plugin.cmd_pump_start), {})], cm.calls
    assert log.of("ERROR") == [], log.of("ERROR")


# ---------------------------------------------------------------------------
# 7. params_in_data=True: warn-мидлвар сверяет data, не конверт (Д3)
# ---------------------------------------------------------------------------


def test_params_in_data_checks_data_not_envelope(monkeypatch) -> None:
    """Контракт плагина виден receive-мидлвару: ``data={"speed": 1.0}`` — без нарушения, ``data={}`` — нарушение.

    Образец — ``test_message_guards.py::test_contract_warn_logs_but_passes``: реестр — тот же объект,
    что держит мидлвар, наполнение плагином видно без повторной проводки. fence off — изолируем контракт.
    """
    monkeypatch.setenv("FW_FENCE", "0")
    monkeypatch.delenv("FW_CONTRACTS_STRICT", raising=False)
    router = RouterManager("devices")
    services = _Services(name="devices", router_manager=router)
    BuiltinCommands(services)._register_message_guards()

    plugin = _Pump()
    plugin._do_configure(_ctx(services, plugin_name=plugin.name))

    good = {"type": "command", "command": "pump_start", "data": {"speed": 1.0}}
    assert router._recv_mw.apply(good) is good
    assert router._stats["contract_violations"] == 0, "параметры не сверены с data (конверт вместо payload)"

    bad = {"type": "command", "command": "pump_start", "data": {}}
    assert router._recv_mw.apply(bad) is bad  # warn не дропает
    assert router._stats["contract_violations"] == 1, "обязательный speed в data отсутствует — нарушение не посчитано"


# ---------------------------------------------------------------------------
# 8. Имя команды занято: контракт не ставится, броска нет
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_taken_name_no_contract() -> None:
    """Второй плагин на занятое имя: ERROR «уже зарегистрирована», реестр остаётся на модели первого (Д1).

    Бросок здесь недопустим — в отличие от конфликта моделей на СВОБОДНОМ имени (тест 5): занятое имя
    озвучено ERROR'ом, контракт чужой модели в реестр не пишется.
    """
    services = _Services(name="f8f_taken_probe", router_manager=object())
    cm = CommandManager("f8f_taken_cm")
    cm.initialize()
    services.command_manager = cm
    try:
        first = _Pump()
        first._do_configure(_ctx(services, plugin_name=first.name))
        assert cm.get_command_info("pump_start") is not None
        registry = services.contract_registry
        assert registry is not None, "плагин обязан лениво создать реестр на configure"

        second = _PumpOther()
        second._do_configure(_ctx(services, plugin_name=second.name))  # не бросает

        contract = registry.get("pump_start")
        assert contract is not None and contract.schema is PumpStart, (
            "контракт второго плагина не должен ставиться при занятом имени команды"
        )
        taken = [e for e in _errors(services) if "уже зарегистрирована" in e]
        assert len(taken) == 1, _errors(services)
    finally:
        cm.shutdown()


# ---------------------------------------------------------------------------
# 9. Запертая команда (run_locked_commands) сохраняет контракт
# ---------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_run_locked_command_keeps_contract() -> None:
    """``run_locked_commands: ["pump_start"]`` + ``contract``: контракт в реестре, отказ ``error: "running"`` цел.

    TRAPS: механизм запрета не трогаем — тест только НАБЛЮДАЕТ литерал отказа при взведённом флаге
    и проверяет, что обёртка ``_run_guarded`` не отняла у команды контракт.
    """
    services = _Services(name="f8f_locked_probe", router_manager=object())
    cm = CommandManager("f8f_locked_cm")
    cm.initialize()
    services.command_manager = cm
    flag = threading.Event()
    flag.set()
    services._run_active = flag
    try:
        plugin = _Pump()
        plugin._do_configure(_ctx(services, config={"run_locked_commands": ["pump_start"]}, plugin_name=plugin.name))

        reply = cm.handle_command({"command": "pump_start", "data": {}})
        assert reply == RUN_REFUSAL, reply

        registry = services.contract_registry
        assert registry is not None
        contract = registry.get("pump_start")
        assert contract is not None and contract.schema is PumpStart, (
            "запертая команда потеряла контракт — обёртка _run_guarded не должна влиять на реестр"
        )
    finally:
        cm.shutdown()


@pytest.mark.parametrize("name", ["", "  ", 42, None])
def test_invalid_command_name_never_reaches_dispatcher(name: Any) -> None:
    services = _Services(name="invalid_key", router_manager=object())
    services.contract_registry = MessageContractRegistry()
    plugin = _Pump()
    plugin.commands = {name: "cmd_pump_start", "pump_start": "cmd_pump_start"}
    plugin._do_configure(_ctx(services, plugin_name=plugin.name))
    assert set(services.command_manager.commands) == {"pump_start"}
    assert len(_errors(services)) == 1


def test_wrong_contract_location_rejected_before_registration() -> None:
    services = _Services(name="wrong_location", router_manager=object())
    registry = services.contract_registry = MessageContractRegistry()
    existing = registry.register("pump_start", PumpStart, params_in_data=False)
    with pytest.raises(ValueError, match="params_in_data"):
        _Pump()._do_configure(_ctx(services, plugin_name="pump"))
    assert not services.command_manager.commands
    assert registry.get("pump_start") is existing


def test_inaccessible_registry_read_once_per_plugin() -> None:
    class Broken:
        reads = 0

        @property
        def contract_registry(self) -> Any:
            self.reads += 1
            raise RuntimeError("unavailable")

    log = _Log()
    cm = _RecordingCM()
    ctx = _Ctx(cm, log)
    ctx.services = Broken()
    _PumpTwoCommands()._auto_register_commands(ctx)
    assert ctx.services.reads == 1
    assert len(cm.calls) == 2
    assert len(log.of("WARNING")) == 1


class SortInput(BaseModel):
    ticket: str
    bin: int


def _operation_entry(command: str, model: type[BaseModel], operation: Any) -> dict:
    class Provider(_Pump):
        commands = {command: "cmd_pump_start"}

        def command_options(self, command_name: str) -> dict:
            return {"contract": model, "metadata": {"operation": operation, "internal": self}}

    services = _Services(name="operation", router_manager=object())
    cm = CommandManager("operation_cm")
    cm.initialize()
    services.command_manager = cm
    try:
        Provider()._do_configure(_ctx(services, plugin_name="provider"))
        BuiltinCommands(services)._register_introspect_commands()
        reply = cm.handle_command({"command": "introspect.capabilities", "data": {}})
        assert reply["success"], reply
        return next(e for e in reply["commands"] if e["name"] == command)
    finally:
        cm.shutdown()


@pytest.mark.parametrize(
    ("name", "key", "path"),
    [
        ("sort_bin", "ticket", "devices.state.{device_id}.results"),
        ("robot_enqueue_job", "job_id", "devices.state.{device_id}.job_outcomes"),
    ],
)
def test_async_operation_exposed_with_schema(name: str, key: str, path: str) -> None:
    class RobotInput(BaseModel):
        job_id: str

    model = SortInput if key == "ticket" else RobotInput
    expected = dict(
        mode="async", key=key, output=path, type="OperationSnapshot", order_by="device_id", stop_class=False
    )
    source = dict(expected, credentials="secret", callback=lambda: 1, model=model)
    entry = _operation_entry(name, model, source)
    assert entry["operation"] == expected
    assert {"name": key, "type": "str", "required": True} in entry["params_schema"]
    assert "internal" not in entry
    entry["operation"]["key"] = "modified"
    assert source["key"] == key


def test_sync_operation_exports_no_private_metadata() -> None:
    class SetFreq(BaseModel):
        freq_hz: float

    entry = _operation_entry("vfd_set_freq", SetFreq, {"mode": "sync", "secret": "x", "key": "ticket"})
    assert entry["operation"] == {"mode": "sync"}
    assert entry["params_schema"] == [{"name": "freq_hz", "type": "float", "required": True}]


@pytest.mark.parametrize(
    "operation",
    [
        None,
        [],
        {},
        {"mode": "other"},
        {"mode": "async"},
        {"mode": "sync", "stop_class": 0},
        {"mode": "async", "key": "x", "output": str, "type": "T"},
        {"mode": "async", "key": "x", "output": " ", "type": "T"},
    ],
)
def test_legacy_without_operation_unchanged(operation: Any) -> None:
    entry = _operation_entry("pump_start", PumpStart, operation)
    assert set(entry) == {"name", "description", "tags", "params_schema"}


def test_failed_fallback_cannot_install_contract_or_advertise_operation() -> None:
    class Rejecting(_RecordingCM):
        def register_command(self, *args: Any, **kwargs: Any) -> bool:
            self.calls.append((args, kwargs))
            return False

    class Provider(_Pump):
        def command_options(self, command_name: str) -> dict:
            return {
                "executor": "missing",
                "contract": PumpStart,
                "expects_full_message": True,
                "metadata": {"operation": {"mode": "sync", "order_by": "id"}, "description": "Pump"},
            }

    cm = Rejecting()
    ctx = _Ctx(cm, _Log())
    services = _Services(name="unregistered", router_manager=object())
    services.contract_registry = MessageContractRegistry()
    ctx.services = services
    Provider()._auto_register_commands(ctx)
    assert len(cm.calls) == 2
    assert services.contract_registry.get("pump_start") is None
    assert cm.calls[1][1] == {"metadata": {"description": "Pump"}, "expects_full_message": True}
    assert "operation" in cm.calls[0][1]["metadata"]
