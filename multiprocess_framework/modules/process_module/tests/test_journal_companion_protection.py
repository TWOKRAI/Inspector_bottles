"""Task 1.5m-fix: политика слоёв секции ``documents`` в точке сборки приёмника — сторона фреймворка.

Фабрика приёмника фальшивая и несёт ``resolve_layers``; ``Services`` не импортируется. Сценарии с
настоящим журналом — ``Services/journal/tests/test_companion_protection.py``.

Политика фальшивой фабрики: слой выше не меняет фабрику и ключи ``config.locked``,
``config.protected_floor`` (строка отказа), прочие ключи ``config`` принимает; защищённые журналы —
``config.protected_floor``.
"""

from __future__ import annotations

import copy
import logging
import threading
from pathlib import Path
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_companion import (
    compose_recipe_layer,
    write_companion,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    LAYER_RECIPE,
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_reload import apply_observability_layers
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    document_plane_report,
    documents_overlay_name,
    effective_documents,
    unwire_document_sink,
    wire_document_sink,
)

RESOLVER_CALLS: list[tuple[Any, Any, str]] = []
BUILT: list[dict] = []


class _Sink:
    def __init__(self, config: dict) -> None:
        self.config = copy.deepcopy(config)

    def append(self, document: dict) -> bool:
        return True

    def close(self) -> None:
        return None


def fake_sink(config: dict) -> _Sink:
    BUILT.append(copy.deepcopy(config))
    return _Sink(config)


def _fake_resolve(app_section: Any, overlay_section: Any, overlay_name: str) -> dict:
    RESOLVER_CALLS.append((copy.deepcopy(app_section), copy.deepcopy(overlay_section), overlay_name))
    out = copy.deepcopy(app_section)
    config = out.setdefault("config", {})
    rows = []
    over = overlay_section if isinstance(overlay_section, dict) else {}
    if "factory" in over and over["factory"] != out.get("factory"):
        rows.append({"journal": "", "field": "factory", "layer": overlay_name, "kind": "invalid"})
    for key, value in (over.get("config") or {}).items():
        if key in ("locked", "protected_floor"):
            rows.append({"journal": "", "field": key, "layer": overlay_name, "kind": "invalid"})
        else:
            config[key] = value
    if rows:
        config["rejected_overrides"] = rows
    return out


fake_sink.resolve_layers = _fake_resolve


def raising_sink(config: dict) -> _Sink:
    return _Sink(config)


def _mutate_then_raise(app_section: Any, overlay_section: Any, overlay_name: str) -> dict:
    app_section["config"]["locked"] = "MUTATED"  # вход — копия: слой L1 не должен это увидеть
    raise RuntimeError("SECRET-EXC")


raising_sink.resolve_layers = _mutate_then_raise

FAKE = f"{__name__}:fake_sink"
RAISING = f"{__name__}:raising_sink"


@pytest.fixture(autouse=True)
def _clean() -> None:
    RESOLVER_CALLS.clear()
    BUILT.clear()


def _bounded(call, timeout: float = 5.0) -> Any:
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["value"] = call()
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не завершился за {timeout} с"
    if "error" in result:
        raise result["error"]
    return result.get("value")


def _l1(factory: str = FAKE, **config: Any) -> dict[str, Any]:
    return {"factory": factory, "config": {"locked": "L1", "protected_floor": {"refusals": {}}, **config}}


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
            "observability_app": app if app is not None else {"documents": _l1()},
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

    def update_config(self, key: str, value: Any) -> None:
        self._data[key] = value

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


def _boot(svc: _Svc) -> Any:
    def run() -> Any:
        body, _source, _refs = compose_recipe_layer(svc)
        process_observability_layers(svc).replace_layer(LAYER_RECIPE, body, origin="test:boot")
        return wire_document_sink(svc)

    return _bounded(run)


def _close(svc: _Svc) -> None:
    _bounded(lambda: unwire_document_sink(svc))


def _row(field: str, layer: str) -> dict[str, str]:
    return {"journal": "", "field": field, "layer": layer, "kind": "invalid"}


def _refusal_lines(svc: _Svc, layer: str) -> list[str]:
    return [text for text in svc.warnings if f"отказ слоя {layer}" in text]


# -- сборка приёмника --------------------------------------------------------


def test_boot_companion_goes_through_l1_policy_and_l2_stays_raw(recipe: Path) -> None:
    """Было (1.5m): L2 и resolve() несли разрешённую секцию. Стало: L2 сырое, защита — на приёмнике."""
    _companion(recipe, {"factory": "", "config": {"locked": "SECRET-L2", "free": 1}})
    svc = _Svc(recipe)
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        assert process_observability_layers(svc).recipe["documents"] == {
            "factory": "",
            "config": {"locked": "SECRET-L2", "free": 1},
        }
        assert process_observability_layers(svc).resolve()["documents"]["factory"] == ""
        assert sink.config["locked"] == "L1"
        assert sink.config["free"] == 1
        assert sink.config["rejected_overrides"] == [_row("factory", "companion"), _row("locked", "companion")]
        assert len(_refusal_lines(svc, "companion")) == 2
        assert not [text for text in svc.warnings if "SECRET-L2" in text]
    finally:
        _close(svc)


def test_compose_recipe_layer_returns_documents_as_written(recipe: Path) -> None:
    """6а: журнальной ветки в compose_recipe_layer нет — слой отдаётся как есть, голоса нет."""
    _companion(recipe, {"factory": ""})
    svc = _Svc(recipe)

    body, _source, _refs = _bounded(lambda: compose_recipe_layer(svc))

    assert body["documents"] == {"factory": ""}
    assert RESOLVER_CALLS == []
    assert _refusal_lines(svc, "companion") == []


@pytest.mark.parametrize(
    ("base", "companion", "session", "expected"),
    [
        (None, None, None, "recipe"),
        ({"documents": {"config": {"x": 1}}}, None, None, "recipe"),
        (None, {"config": {"x": 1}}, None, "companion"),
        ({"documents": {"config": {"x": 1}}}, {"config": {"y": 2}}, None, "companion"),
        ({"documents": {"config": {"x": 1}}}, None, {"documents": {}}, "runtime"),
    ],
    ids=["nothing", "base_only", "companion_only", "base_and_companion", "session"],
)
def test_overlay_name_rule(
    recipe: Path, base: dict | None, companion: dict | None, session: dict | None, expected: str
) -> None:
    if companion is not None:
        _companion(recipe, companion)
    svc = _Svc(recipe, base=base)
    body, _source, _refs = compose_recipe_layer(svc)
    layers = process_observability_layers(svc)
    layers.replace_layer(LAYER_RECIPE, body, origin="test:boot")
    if session is not None:
        layers.session = session

    assert documents_overlay_name(svc, layers) == expected


# -- hazard: то, что приёмка не ловит ----------------------------------------


def test_rewire_on_same_svc_resets_overlay_dropped(recipe: Path) -> None:
    _companion(recipe, {"config": {"free": 1}})
    svc = _Svc(recipe, app={"documents": _l1(RAISING)})
    first = _boot(svc)
    assert first is not None, svc.warnings
    assert document_plane_report(svc)["documents"]["overlay_dropped"] == "RuntimeError"
    _close(svc)

    write_companion(recipe, {"processes": {"seg": {"log_level": "INFO"}}})  # documents слоёв выше больше нет
    second = _boot(svc)
    try:
        assert second is not None, svc.warnings
        assert "overlay_dropped" not in document_plane_report(svc)["documents"]
    finally:
        _close(svc)


def test_effective_documents_itself_says_nothing(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    _companion(recipe, {"factory": "", "config": {"locked": "x"}})
    svc = _Svc(recipe, app={"documents": _l1(RAISING)})
    body, _source, _refs = compose_recipe_layer(svc)
    layers = process_observability_layers(svc)
    layers.replace_layer(LAYER_RECIPE, body, origin="test:boot")
    svc.warnings.clear()

    with caplog.at_level(logging.DEBUG):
        section, failure = _bounded(lambda: effective_documents(layers, "companion"))

    assert failure == "RuntimeError"
    assert section == _l1(RAISING)
    assert svc.warnings == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_resolver_gets_copies_and_l1_layer_survives_its_mutation(recipe: Path) -> None:
    _companion(recipe, {"config": {"free": 1}})
    svc = _Svc(recipe, app={"documents": _l1(RAISING)})
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        assert sink.config["locked"] == "L1"
        assert process_observability_layers(svc).app["documents"] == _l1(RAISING)
        assert process_observability_layers(svc).recipe["documents"] == {"config": {"free": 1}}
    finally:
        _close(svc)


def test_failure_warning_has_class_name_and_no_exception_text(recipe: Path) -> None:
    _companion(recipe, {"config": {"free": "SECRET-VALUE"}})
    svc = _Svc(recipe, app={"documents": _l1(RAISING)})
    sink = _boot(svc)
    try:
        named = [text for text in svc.warnings if "RuntimeError" in text]
        assert len(named) == 1, svc.warnings
        assert not [text for text in svc.warnings if "SECRET" in text], svc.warnings
    finally:
        _close(svc)
    assert sink is not None


# -- перечитка и switch: ответ называет отказ, приёмник не пересобирается -----


def test_companion_reload_reports_rejected_rows_and_keeps_sink(recipe: Path) -> None:
    """Было (1.5m): после перечитки L2 нёс разрешённую секцию со строками отказа. Стало: L2 сырое, строки — в ответе."""
    svc = _Svc(recipe)
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink is not None, svc.warnings
        built_before = len(BUILT)
        _companion(recipe, {"factory": ""})

        answer = _bounded(
            lambda: svc.command_manager.handle_command(
                {"command": "config.reload", "data": {"observability_recipe_reload": True}}
            )
        )

        assert answer["success"] is True, answer
        assert answer["documents_rejected"] == [_row("factory", "companion")]
        assert "documents_overlay_dropped" not in answer
        assert len(_refusal_lines(svc, "companion")) == 1
        assert process_observability_layers(svc).recipe["documents"] == {"factory": ""}
        assert svc.document_sink is sink
        assert len(BUILT) == built_before
        assert "rejected_overrides" not in sink.config
    finally:
        _close(svc)


def test_reload_reports_overlay_dropped_class(recipe: Path) -> None:
    svc = _Svc(recipe, app={"documents": _l1(RAISING)})
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink is not None, svc.warnings
        _companion(recipe, {"config": {"free": 1}})

        answer = _bounded(
            lambda: svc.command_manager.handle_command(
                {"command": "config.reload", "data": {"observability_recipe_reload": True}}
            )
        )

        assert answer["success"] is True, answer
        assert answer["documents_overlay_dropped"] == "RuntimeError"
        assert "documents_rejected" not in answer
    finally:
        _close(svc)


def test_reload_without_refusals_has_no_documents_keys(recipe: Path) -> None:
    svc = _Svc(recipe)
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink is not None, svc.warnings
        _companion(recipe, {"config": {"free": 1}})

        answer = _bounded(
            lambda: svc.command_manager.handle_command(
                {"command": "config.reload", "data": {"observability_recipe_reload": True}}
            )
        )

        assert answer["success"] is True, answer
        assert "documents_rejected" not in answer
        assert "documents_overlay_dropped" not in answer
    finally:
        _close(svc)


def test_switch_reports_rejected_rows_of_new_recipe(recipe: Path) -> None:
    svc = _Svc(recipe)
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink is not None, svc.warnings
        answer = _bounded(
            lambda: svc.command_manager.handle_command(
                {
                    "command": "config.reload",
                    "data": {
                        "observability_recipe": {"processes": {"seg": {"documents": {"factory": ""}}}},
                        "observability_recipe_path": str(recipe),
                    },
                }
            )
        )

        assert answer["success"] is True, answer
        assert answer["documents_rejected"] == [_row("factory", "recipe")]
        assert svc.document_sink is sink
    finally:
        _close(svc)


# -- второй и третий читатели секции (п.5) ------------------------------------


def test_observe_false_names_protected_journals_from_effective_section(recipe: Path) -> None:
    """Защищённые журналы — из секции политики L1, а не из сырого L2 (там пола нет)."""
    app = {
        "documents": _l1(commands={"default": "refusals"}),
        "commands": {"observe": False},
    }
    _companion(recipe, {"config": {"protected_floor": {}}})
    svc = _Svc(recipe, app=app)
    sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        assert process_observability_layers(svc).resolve()["documents"]["config"]["protected_floor"] == {}
        lines = [text for text in svc.warnings if "наблюдатели команд выключены" in text]
        assert len(lines) == 1, svc.warnings
        assert "refusals" in lines[0]
        assert document_plane_report(svc)["commands"] == {"observe": False, "protected_journals": ["refusals"]}
    finally:
        _close(svc)


def test_reload_observe_line_reads_effective_section(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    svc = _Svc(recipe, app={"documents": _l1(commands={"default": "refusals"})})
    layers = process_observability_layers(svc)
    layers.replace_layer(LAYER_RECIPE, {"documents": {"config": {"protected_floor": {}}}}, origin="test:writer")
    layers.session = {"commands": {"observe": False}}

    with caplog.at_level(logging.WARNING):
        apply_observability_layers(layers, command=svc.command_manager, origin="test:reload")

    lines = [r.getMessage() for r in caplog.records if "наблюдатели команд выключены" in r.getMessage()]
    assert len(lines) == 1
    assert "refusals" in lines[0]
