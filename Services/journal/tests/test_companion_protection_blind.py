"""Слепая приёмка 1.5m-fix, часть A со сценариями настоящего журнала (A1-A9, A15, A16, A18-A21).

Тесты написаны до реализации по файлу приёмки. Ожидаемые значения — литералы из него.
Журнал настоящий, хранилище в памяти. Всё, что может зависнуть, идёт в daemon-потоке с join(timeout).
"""

from __future__ import annotations

import functools
import logging
import threading
from pathlib import Path
from typing import Any

import pytest

from Services.journal.policy import publish_policy, resolve_journal_config, widen_policy
from Services.journal.wiring import make_journal_sink
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_manager_module.process.process_manager_process import (
    ProcessManagerProcess,
)
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_companion import (
    compose_recipe_layer,
    write_companion,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    LAYER_RECIPE,
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    unwire_document_sink,
    wire_document_sink,
)

FULL_FACTORY = "Services.journal.wiring:make_journal_sink"
SHORT_FACTORY = "Services.journal:make_journal_sink"
MEMORY_FACTORY = "Services.journal.memory_storage:make"


@functools.wraps(make_journal_sink)
def wrapped_journal_sink(config: dict) -> Any:
    """Обёртка через functools.wraps (A3, A16)."""
    return make_journal_sink(config)


def bare_journal_wrapper(config: dict) -> Any:
    """Обёртка без атрибутов (A16)."""
    return make_journal_sink(config)


WRAPPED_FACTORY = f"{__name__}:wrapped_journal_sink"
BARE_FACTORY = f"{__name__}:bare_journal_wrapper"


def _bounded(call, timeout: float = 5.0) -> Any:
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не завершился за {timeout} с"
    if "error" in result:
        raise result["error"]
    return result.get("value")


def _l1(factory: str = FULL_FACTORY) -> dict[str, Any]:
    return {
        "factory": factory,
        "config": {
            "default_storage": "main",
            "storages": {"main": {"factory": MEMORY_FACTORY, "config": {}}},
            "journals": {
                "command_refusal": {"protected": True, "delivery": "queued"},
                "audit": {"delivery": "sync"},
            },
            "commands": {
                "default": "command_refusal",
                "unknown": "command_refusal",
                "routes": {"probe.refused": "command_refusal"},
            },
        },
    }


class _Svc:
    def __init__(self, recipe: Path, *, app: dict | None = None, base: dict | None = None) -> None:
        self.name = "seg"
        self.command_manager = CommandManager(manager_name="seg")
        assert self.command_manager.initialize()
        self.logger_manager = None
        self.error_manager = None
        self.stats_manager = None
        self.worker_manager = None
        self.router_manager = None
        self._state_proxy = None
        self._heartbeat = None
        self.warnings: list[str] = []
        self._data = {
            "observability_app": app if app is not None else {"documents": resolve_journal_config(_l1(), None)},
            "observability_override": base or {},
            "observability_recipe_path": str(recipe),
        }

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_error(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None

    def _log_debug(self, message: str, **kwargs: Any) -> None:
        return None


@pytest.fixture
def recipe(tmp_path: Path) -> Path:
    path = tmp_path / "demo.yaml"
    path.write_text("name: demo\n", encoding="utf-8")
    return path


def _companion(recipe: Path, documents: dict) -> None:
    write_companion(recipe, {"processes": {"seg": {"documents": documents}}})


def _refresh(svc: _Svc) -> None:
    body, _source, _refs = _bounded(lambda: compose_recipe_layer(svc))
    layers = process_observability_layers(svc)
    _bounded(lambda: layers.replace_layer(LAYER_RECIPE, body, origin="test:boot"))


def _wire(svc: _Svc) -> Any:
    sink = _bounded(lambda: wire_document_sink(svc))
    assert sink is not None, f"плоскость документов не поднята; предупреждения: {svc.warnings}"
    return sink


def _boot(svc: _Svc) -> Any:
    _refresh(svc)
    return _wire(svc)


def _close(svc: _Svc) -> None:
    _bounded(lambda: unwire_document_sink(svc))


def _row(journal: str, field: str, layer: str, kind: str = "invalid") -> dict[str, str]:
    return {"journal": journal, "field": field, "layer": layer, "kind": kind}


def _said(svc: _Svc, caplog: pytest.LogCaptureFixture, needle: str) -> list[str]:
    """Все предупреждения с ``needle``: голос процесса и стандартный logging (уровень WARNING и выше)."""
    voiced = [text for text in svc.warnings if needle in text]
    logged = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and needle in r.getMessage()]
    return voiced + logged


# -- A1-A3: фабрика под другим именем и под обёрткой ----------------------


@pytest.mark.parametrize("factory", [SHORT_FACTORY, WRAPPED_FACTORY], ids=["a1_short_name", "a3_wraps"])
def test_a1_a3_companion_cannot_disable_plane_of_renamed_factory(recipe: Path, factory: str) -> None:
    _companion(recipe, {"factory": ""})
    svc = _Svc(recipe, app={"documents": resolve_journal_config(_l1(factory), None)})
    sink = _boot(svc)
    try:
        assert sink.passport("command_refusal")["protected"] is True
        assert sink.stats()["rejected_overrides"] == [
            {"journal": "", "field": "factory", "layer": "companion", "kind": "invalid"}
        ]
    finally:
        _close(svc)


@pytest.mark.parametrize("factory", [SHORT_FACTORY, WRAPPED_FACTORY], ids=["a2_short_name", "a2_wraps"])
def test_a2_companion_cannot_unprotect_journal(recipe: Path, factory: str) -> None:
    _companion(recipe, {"config": {"journals": {"command_refusal": {"protected": False}}}})
    svc = _Svc(recipe, app={"documents": resolve_journal_config(_l1(factory), None)})
    sink = _boot(svc)
    try:
        assert sink.passport("command_refusal")["protected"] is True
        assert {"journal": "command_refusal", "field": "protected", "layer": "companion", "kind": "unprotect"} in (
            sink.stats()["rejected_overrides"]
        )
    finally:
        _close(svc)


# -- A4, A5: строки L1 сохраняются, строки слоя выше названы по слою -------


def _l1_with_recipe_row() -> dict[str, Any]:
    return resolve_journal_config(_l1(), {"config": {"default_storage": "other"}})


def test_a4_l1_row_is_kept_and_companion_row_added(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    _companion(recipe, {"factory": ""})
    svc = _Svc(recipe, app={"documents": _l1_with_recipe_row()})
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink.stats()["rejected_overrides"] == [
            {"journal": "", "field": "default_storage", "layer": "recipe", "kind": "invalid"},
            {"journal": "", "field": "factory", "layer": "companion", "kind": "invalid"},
        ]
        assert sink.stats()["policy_rejected"] == 2
        lines = _said(svc, caplog, "отказ слоя companion")
        assert len(lines) == 1, lines
    finally:
        _close(svc)


def test_a5_two_companion_rows_and_no_secret_values(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    _companion(recipe, {"factory": "secret_mod:SECRET-FACTORY", "config": {"default_storage": "SECRET-STORE"}})
    svc = _Svc(recipe, app={"documents": _l1_with_recipe_row()})
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink.stats()["rejected_overrides"] == [
            {"journal": "", "field": "default_storage", "layer": "recipe", "kind": "invalid"},
            {"journal": "", "field": "factory", "layer": "companion", "kind": "invalid"},
            {"journal": "", "field": "default_storage", "layer": "companion", "kind": "invalid"},
        ]
        lines = _said(svc, caplog, "отказ слоя companion")
        assert len(lines) == 2, lines
        for secret in ("SECRET-FACTORY", "SECRET-STORE"):
            assert not [text for text in svc.warnings if secret in text]
            assert secret not in str(sink.stats())
    finally:
        _close(svc)


# -- A6-A9: другие дороги в L2 ---------------------------------------------


def test_a6_recipe_base_cannot_disable_plane(recipe: Path) -> None:
    svc = _Svc(recipe, base={"documents": {"factory": ""}})
    sink = _boot(svc)
    try:
        assert sink.passport("command_refusal")["protected"] is True
        assert sink.stats()["rejected_overrides"] == [
            {"journal": "", "field": "factory", "layer": "recipe", "kind": "invalid"}
        ]
    finally:
        _close(svc)


def test_a7_any_l2_writer_cannot_disable_plane(recipe: Path) -> None:
    svc = _Svc(recipe)
    layers = process_observability_layers(svc)
    _bounded(lambda: layers.replace_layer(LAYER_RECIPE, {"documents": {"factory": ""}}, origin="test:writer"))
    sink = _wire(svc)
    try:
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(svc)


def test_a8_orchestrator_switch_road_keeps_protection(recipe: Path) -> None:
    write_companion(recipe, {"processes": {"seg": {"documents": {"factory": ""}}}})
    self_like = _Svc(recipe)
    assert self_like.name == "seg"

    body, source = _bounded(
        lambda: ProcessManagerProcess._compose_own_recipe_layer(
            self_like, {"observability_recipe": {}, "observability_recipe_path": str(recipe)}
        )
    )

    assert body["documents"] == {"factory": ""}
    layers = process_observability_layers(self_like)
    _bounded(lambda: layers.replace_layer(LAYER_RECIPE, body, source=source, origin="test:switch"))
    sink = _wire(self_like)
    try:
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(self_like)


def test_a9_persisted_session_cannot_disable_plane_after_restart(recipe: Path) -> None:
    svc = _Svc(recipe)
    layers = process_observability_layers(svc)
    layers.session = {"documents": {"factory": ""}}
    BuiltinCommands(svc)._register_observability_commands()

    answer = _bounded(lambda: svc.command_manager.handle_command({"command": "observability.persist", "data": {}}))

    assert answer["success"] is True, answer
    restarted = _Svc(recipe)
    sink = _boot(restarted)
    try:
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(restarted)


# -- A15, A16, A21: признак фабрики журнала в политике ----------------------


@pytest.mark.parametrize("factory", [SHORT_FACTORY, FULL_FACTORY], ids=["short_name", "control_full_name"])
def test_a15_publish_policy_reports_bad_route_for_any_name(factory: str) -> None:
    section = _l1(factory)
    section["config"]["commands"]["default"] = "nojournal"

    report = _bounded(lambda: publish_policy(section))

    assert report["bad_routes"] == ["nojournal"]


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        (SHORT_FACTORY, True),
        (WRAPPED_FACTORY, True),
        (BARE_FACTORY, False),
        ("no_such_pkg_xyz.mod:make", False),
        (None, False),
    ],
    ids=["short_name", "wraps", "bare_wrapper", "missing_package", "none"],
)
def test_a16_is_journal_factory(factory: str | None, expected: bool) -> None:
    from Services.journal.policy import is_journal_factory

    assert _bounded(lambda: is_journal_factory(factory)) is expected


@pytest.mark.parametrize("factory", [SHORT_FACTORY, FULL_FACTORY], ids=["short_name", "control_full_name"])
def test_a21_widen_policy_keeps_wider_limits_for_any_name(factory: str) -> None:
    def mk(retention: int, cap: int) -> dict:
        return {"factory": factory, "config": {"journals": {"audit": {"retention_sec": retention, "cap_rows": cap}}}}

    widened = _bounded(lambda: widen_policy(mk(100, 10), mk(10, 5)))

    assert widened["config"]["journals"]["audit"] == {"retention_sec": 100.0, "cap_rows": 10}


# -- A18-A20: живая перечитка и слой рантайма ------------------------------


def test_a18_reload_reports_rejected_companion(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    svc = _Svc(recipe)
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
        try:
            BuiltinCommands(svc)._register_observability_commands()
            _companion(recipe, {"factory": ""})

            answer = _bounded(
                lambda: svc.command_manager.handle_command(
                    {"command": "config.reload", "data": {"observability_recipe_reload": True}}
                )
            )

            assert answer["success"] is True, answer
            assert answer.get("documents_rejected") == [
                {"journal": "", "field": "factory", "layer": "companion", "kind": "invalid"}
            ], answer
            lines = _said(svc, caplog, "отказ слоя companion")
            assert len(lines) == 1, lines
            assert sink.passport("command_refusal")["protected"] is True
            assert sink.stats()["policy_rejected"] == 0
        finally:
            _close(svc)


def test_a19_session_cannot_disable_plane_and_row_says_runtime(recipe: Path) -> None:
    svc = _Svc(recipe)
    _refresh(svc)
    process_observability_layers(svc).session = {"documents": {"factory": ""}}
    sink = _wire(svc)
    try:
        assert sink.passport("command_refusal")["protected"] is True
        assert sink.stats()["rejected_overrides"] == [
            {"journal": "", "field": "factory", "layer": "runtime", "kind": "invalid"}
        ]
    finally:
        _close(svc)


def test_a20_companion_under_session_is_reported_as_runtime(recipe: Path) -> None:
    _companion(recipe, {"config": {"default_storage": "other"}})
    svc = _Svc(recipe)
    _refresh(svc)
    process_observability_layers(svc).session = {"documents": {"factory": ""}}
    sink = _wire(svc)
    try:
        rows = sink.stats()["rejected_overrides"]
        assert sorted(rows, key=lambda row: row["field"]) == [
            _row("", "default_storage", "runtime"),
            _row("", "factory", "runtime"),
        ], rows
    finally:
        _close(svc)
