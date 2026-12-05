"""Слепая приёмка 1.5m-fix: протокол ``resolve_layers`` фабрики приёмника документов (A10-A14, A17).

Тесты написаны до реализации по файлу приёмки. Фабрики фальшивые и живут в этом модуле,
``Services`` не импортируется. Всё, что может зависнуть, идёт в daemon-потоке с join(timeout).
"""

from __future__ import annotations

import copy
import logging
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.configs.observability_companion import (
    compose_recipe_layer,
    write_companion,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    LAYER_RECIPE,
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    document_plane_report,
    unwire_document_sink,
    wire_document_sink,
)

# Журналы вызовов фальшивых фабрик; чистятся фикстурой.
RESOLVER_CALLS: list[tuple[Any, Any, Any]] = []
OVERLAY_FACTORY_CALLS: list[dict] = []


class _Sink:
    def __init__(self, config: dict, built_by: str) -> None:
        self.config = copy.deepcopy(config)
        self.built_by = built_by

    def append(self, document: dict) -> bool:
        return True

    def close(self) -> None:
        return None


# -- фабрики ---------------------------------------------------------------


def factory_raising(config: dict) -> _Sink:
    return _Sink(config, "raising")


def _resolve_raises(app_section: Any, overlay_section: Any, overlay_name: str) -> dict:
    RESOLVER_CALLS.append((copy.deepcopy(app_section), copy.deepcopy(overlay_section), overlay_name))
    raise RuntimeError("SECRET-EXC")


factory_raising.resolve_layers = _resolve_raises


def factory_returns_none(config: dict) -> _Sink:
    return _Sink(config, "returns_none")


def _resolve_none(app_section: Any, overlay_section: Any, overlay_name: str) -> None:
    RESOLVER_CALLS.append((copy.deepcopy(app_section), copy.deepcopy(overlay_section), overlay_name))
    return None


factory_returns_none.resolve_layers = _resolve_none


def factory_returns_list(config: dict) -> _Sink:
    return _Sink(config, "returns_list")


def _resolve_list(app_section: Any, overlay_section: Any, overlay_name: str) -> list:
    RESOLVER_CALLS.append((copy.deepcopy(app_section), copy.deepcopy(overlay_section), overlay_name))
    return ["SECRET-EXC"]


factory_returns_list.resolve_layers = _resolve_list


def factory_resolving(config: dict) -> _Sink:
    return _Sink(config, "resolving")


def _resolve_ok(app_section: Any, overlay_section: Any, overlay_name: str) -> dict:
    RESOLVER_CALLS.append((copy.deepcopy(app_section), copy.deepcopy(overlay_section), overlay_name))
    return {"factory": f"{__name__}:factory_resolving", "config": {"from": "resolver"}}


factory_resolving.resolve_layers = _resolve_ok


def factory_plain(config: dict) -> _Sink:
    return _Sink(config, "plain")


def factory_overlay(config: dict) -> _Sink:
    OVERLAY_FACTORY_CALLS.append(copy.deepcopy(config))
    return _Sink(config, "overlay")


# -- харнесс ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_calls() -> None:
    RESOLVER_CALLS.clear()
    OVERLAY_FACTORY_CALLS.clear()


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


class _Svc:
    def __init__(self, recipe: Path, *, app: dict, base: dict | None = None) -> None:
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
            "observability_app": app,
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


def _companion(recipe: Path, section: dict) -> None:
    write_companion(recipe, {"processes": {"seg": section}})


def _boot(svc: _Svc, session: dict | None = None) -> Any:
    def run() -> Any:
        body, _source, _refs = compose_recipe_layer(svc)
        layers = process_observability_layers(svc)
        layers.replace_layer(LAYER_RECIPE, body, origin="test:boot")
        if session is not None:
            layers.session = copy.deepcopy(session)
        return wire_document_sink(svc)

    return _bounded(run)


def _close(svc: _Svc) -> None:
    _bounded(lambda: unwire_document_sink(svc))


def _all_warnings(svc: _Svc, caplog: pytest.LogCaptureFixture) -> list[str]:
    """Голос процесса и стандартный logging (уровень WARNING и выше)."""
    return list(svc.warnings) + [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _l1(factory_name: str) -> dict:
    return {"documents": {"factory": f"{__name__}:{factory_name}", "config": {"origin": "L1"}}}


def _check_overlay_dropped(
    recipe: Path, caplog: pytest.LogCaptureFixture, factory_name: str, class_name: str, road: str
) -> None:
    above = {"documents": {"config": {"origin": "SECRET-VALUE"}}, "log_level": "DEBUG"}
    session = None
    if road == "companion":
        _companion(recipe, above)
    else:
        session = above
    svc = _Svc(recipe, app=_l1(factory_name))
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc, session)
    try:
        warnings = _all_warnings(svc, caplog)
        assert sink is not None, f"приёмник не собран: {warnings}"
        assert sink.config == {"origin": "L1"}
        assert process_observability_layers(svc).resolve()["log_level"] == "DEBUG"
        named = [text for text in warnings if class_name in text]
        assert len(named) == 1, warnings
        assert not [text for text in warnings if "SECRET-EXC" in text or "SECRET-VALUE" in text], warnings
        report = _bounded(lambda: document_plane_report(svc))
        assert report["documents"].get("overlay_dropped") == class_name, report
    finally:
        _close(svc)


# -- A10, A11 --------------------------------------------------------------


@pytest.mark.parametrize("road", ["companion", "session"])
def test_a10_raising_resolver_drops_overlay_and_keeps_l1(
    recipe: Path, caplog: pytest.LogCaptureFixture, road: str
) -> None:
    _check_overlay_dropped(recipe, caplog, "factory_raising", "RuntimeError", road)


@pytest.mark.parametrize("factory_name", ["factory_returns_none", "factory_returns_list"])
def test_a11_non_dict_resolver_drops_overlay_and_keeps_l1(
    recipe: Path, caplog: pytest.LogCaptureFixture, factory_name: str
) -> None:
    _check_overlay_dropped(recipe, caplog, factory_name, "TypeError", "companion")


def test_a10_control_no_failure_has_no_overlay_dropped_key(recipe: Path) -> None:
    _companion(recipe, {"documents": {"config": {"origin": "L2"}}, "log_level": "DEBUG"})
    svc = _Svc(recipe, app=_l1("factory_resolving"))
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        report = _bounded(lambda: document_plane_report(svc))
        assert "overlay_dropped" not in report["documents"], report
    finally:
        _close(svc)


# -- A12 -------------------------------------------------------------------


def test_a12_unimportable_l1_factory_does_not_let_upper_factory_in(recipe: Path) -> None:
    _companion(recipe, {"documents": {"factory": f"{__name__}:factory_overlay"}})
    svc = _Svc(recipe, app={"documents": {"factory": "no_such_pkg_xyz.mod:make", "config": {}}})
    _boot(svc)
    try:
        assert OVERLAY_FACTORY_CALLS == []
        report = _bounded(lambda: document_plane_report(svc))
        assert report["documents"].get("overlay_dropped") == "ModuleNotFoundError", report
    finally:
        _close(svc)


# -- A13, A14 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("app", "expected_config"),
    [
        (
            {"documents": {"factory": f"{__name__}:factory_plain", "config": {"origin": "L1", "keep": 1}}},
            {"origin": "L2", "keep": 1},
        ),
        ({"documents": {"config": {"origin": "L1", "keep": 1}}}, {"origin": "L2", "keep": 1}),
        ({}, {"origin": "L2"}),
    ],
    ids=["l1_factory_without_resolver", "l1_without_factory", "no_l1_documents"],
)
def test_a13_without_l1_resolver_sink_gets_plain_merge(recipe: Path, app: dict, expected_config: dict) -> None:
    _companion(recipe, {"documents": {"factory": f"{__name__}:factory_resolving", "config": {"origin": "L2"}}})
    svc = _Svc(recipe, app=app)
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        assert sink.built_by == "resolving"
        assert sink.config == expected_config
        assert sink.config == process_observability_layers(svc).resolve()["documents"]["config"]
        assert len(RESOLVER_CALLS) == 0
    finally:
        _close(svc)


def test_a14_nothing_above_l1_means_resolver_is_not_called(recipe: Path) -> None:
    svc = _Svc(recipe, app=_l1("factory_resolving"))
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        assert sink.config == {"origin": "L1"}
        assert len(RESOLVER_CALLS) == 0
    finally:
        _close(svc)


# -- протокол: аргументы и применение результата ---------------------------


@pytest.mark.parametrize("road", ["companion", "recipe", "runtime"])
def test_protocol_l1_resolver_gets_both_sections_and_its_result_builds_sink(recipe: Path, road: str) -> None:
    above = {"documents": {"config": {"mark": "above"}}}
    base = None
    session = None
    if road == "companion":
        _companion(recipe, above)
    elif road == "recipe":
        base = above
    else:
        session = above
    svc = _Svc(recipe, app=_l1("factory_resolving"), base=base)
    sink = _boot(svc, session)
    try:
        assert sink is not None, svc.warnings
        assert sink.config == {"from": "resolver"}
        assert RESOLVER_CALLS, "resolve_layers фабрики L1 не позван"
        app_section, overlay_section, overlay_name = RESOLVER_CALLS[-1]
        assert app_section == {"factory": f"{__name__}:factory_resolving", "config": {"origin": "L1"}}
        assert overlay_section == {"config": {"mark": "above"}}
        assert overlay_name == road
    finally:
        _close(svc)


def test_protocol_runtime_overlay_is_l2_with_l3_on_top(recipe: Path) -> None:
    _companion(recipe, {"documents": {"config": {"a": "L2", "b": "L2"}}})
    svc = _Svc(recipe, app=_l1("factory_resolving"))
    sink = _boot(svc, {"documents": {"config": {"b": "L3"}}})
    try:
        assert sink is not None, svc.warnings
        assert RESOLVER_CALLS, "resolve_layers фабрики L1 не позван"
        _app, overlay_section, overlay_name = RESOLVER_CALLS[-1]
        assert overlay_section == {"config": {"a": "L2", "b": "L3"}}
        assert overlay_name == "runtime"
    finally:
        _close(svc)


# -- A17 -------------------------------------------------------------------


def test_a17_framework_code_does_not_name_services_journal() -> None:
    root = Path(__file__).resolve().parents[4]
    assert (root / "multiprocess_framework").is_dir(), root

    found = subprocess.run(
        ["git", "grep", "-n", r"Services\.journal", "--", "multiprocess_framework", ":!*/tests/*", ":!*.md"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    assert found.stdout == ""
    assert found.returncode == 1, found.stderr
