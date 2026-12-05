"""Task 1.5m / 1.5m-fix: слои выше L1 не ослабляют защищённый журнал — сценарии с настоящим журналом.

Перенесено из ``multiprocess_framework/modules/process_module/tests/test_journal_companion_protection.py``
(там теперь сторона фреймворка на фальшивой фабрике). Изменения прежних утверждений (1.5m-fix, TRAPS):
L2 и ``layers.resolve()["documents"]`` несут сырую долю спутника; строк отказа в L2 после перечитки нет
(они в ответе ``documents_rejected``); ``layer`` строк от спутника — ``companion``. Защита проверяется на
приёмнике (``passport``, ``stats()``).
"""

from __future__ import annotations

import copy
import functools
import logging
import threading
from pathlib import Path
from typing import Any

import pytest

from Services.journal.policy import is_journal_factory, resolve_journal_config
from Services.journal.wiring import _resolve_layers, make_journal_sink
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
    unwire_document_sink,
    wire_document_sink,
)

JOURNAL_FACTORY = "Services.journal.wiring:make_journal_sink"
MEMORY_FACTORY = "Services.journal.memory_storage:make"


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


def _l1() -> dict[str, Any]:
    return {
        "factory": JOURNAL_FACTORY,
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


def _refresh(svc: _Svc) -> dict:
    body, _source, _refs = compose_recipe_layer(svc)
    layers = process_observability_layers(svc)
    layers.replace_layer(LAYER_RECIPE, body, origin="test:boot")
    return body


def _boot(svc: _Svc) -> Any:
    _refresh(svc)
    return _bounded(lambda: wire_document_sink(svc))


def _close(svc: _Svc) -> None:
    _bounded(lambda: unwire_document_sink(svc))


def _rejected(field: str, kind: str = "invalid", layer: str = "companion") -> dict[str, str]:
    return {"journal": "", "field": field, "layer": layer, "kind": kind}


# -- перенесено из фреймворка (1.5m), утверждения по 1.5m-fix ------------------


def test_boot_companion_cannot_disable_protected_journal(recipe: Path) -> None:
    """Было: resolve()["documents"]["factory"] == JOURNAL_FACTORY, строка "recipe". Стало: L2 сырое, "companion"."""
    _companion(recipe, {"factory": ""})
    svc = _Svc(recipe)
    sink = _boot(svc)
    try:
        assert sink is not None
        assert process_observability_layers(svc).resolve()["documents"]["factory"] == ""
        assert sink.stats()["rejected_overrides"] == [_rejected("factory")]
        assert sink.stats()["policy_rejected"] == 1
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(svc)


def test_companion_cannot_replace_protected_storage(recipe: Path) -> None:
    _companion(recipe, {"config": {"storages": {"main": {"factory": JOURNAL_FACTORY, "config": {}}}}})
    svc = _Svc(recipe)
    sink = _boot(svc)
    try:
        assert sink is not None
        assert sink.stats()["rejected_overrides"] == [_rejected("storages.main")]
        assert sink.stats()["storages"]["main"]["path"] == ""
        assert sink.passport("command_refusal")["storage"] == "main"
    finally:
        _close(svc)


def test_companion_cannot_replace_default_storage(recipe: Path) -> None:
    _companion(recipe, {"config": {"default_storage": "other"}})
    svc = _Svc(recipe)
    sink = _boot(svc)
    try:
        assert sink is not None
        assert sink.stats()["rejected_overrides"] == [_rejected("default_storage")]
        assert sink.passport("command_refusal")["storage"] == "main"
        assert sink.passport("audit")["storage"] == "main"
    finally:
        _close(svc)


def test_companion_cannot_replace_protected_floor(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    secret = "SENSITIVE-FLOOR-VALUE"
    _companion(recipe, {"config": {"protected_floor": secret}})
    svc = _Svc(recipe)
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink is not None
        assert sink.stats()["rejected_overrides"] == [_rejected("protected_floor")]
        assert sink.stats()["policy_rejected"] == 1
        assert sink.passport("command_refusal")["delivery"] == "queued"
        assert secret not in caplog.text
        assert not [text for text in svc.warnings if secret in text]
        assert secret not in str(sink.stats())
    finally:
        _close(svc)


def test_companion_reload_uses_the_same_protection(recipe: Path) -> None:
    """Было: L2 после перечитки нёс разрешённую секцию и строки отказа. Стало: L2 сырое, строки — в ответе."""
    svc = _Svc(recipe)
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink.stats()["policy_rejected"] == 0
        _companion(recipe, {"factory": ""})

        answer = svc.command_manager.handle_command(
            {"command": "config.reload", "data": {"observability_recipe_reload": True}}
        )

        assert answer["success"] is True
        documents = process_observability_layers(svc).recipe["documents"]
        assert documents == {"factory": ""}
        assert answer["documents_rejected"] == [_rejected("factory")]
        assert process_observability_layers(svc).resolve()["documents"]["factory"] == ""
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(svc)


def test_new_storage_and_unprotected_journal_remain_allowed(recipe: Path) -> None:
    _companion(
        recipe,
        {
            "config": {
                "storages": {"extra": {"factory": MEMORY_FACTORY, "config": {}}},
                "journals": {"user_action": {"storage": "extra", "delivery": "sync"}},
            }
        },
    )
    svc = _Svc(recipe)
    sink = _boot(svc)
    try:
        assert sink is not None
        assert sink.stats()["policy_rejected"] == 0
        assert sink.stats()["rejected_overrides"] == []
        assert sink.passport("user_action")["storage"] == "extra"
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(svc)


def test_observe_false_is_visible_and_names_protected_refusals(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    app = {"documents": resolve_journal_config(_l1(), None), "commands": {"observe": False}}
    svc = _Svc(recipe, app=app)
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink is not None
        lines = [text for text in svc.warnings if "наблюдатели команд выключены" in text]
        assert len(lines) == 1
        assert "command_refusal" in lines[0]
        assert document_plane_report(svc)["commands"] == {
            "observe": False,
            "protected_journals": ["command_refusal"],
        }
    finally:
        _close(svc)


@pytest.mark.parametrize("commands", [{"observe": True}, None], ids=["true", "missing"])
def test_observe_true_and_missing_key_keep_report_and_log_unchanged(
    recipe: Path, caplog: pytest.LogCaptureFixture, commands: dict | None
) -> None:
    app: dict[str, Any] = {"documents": resolve_journal_config(_l1(), None)}
    if commands is not None:
        app["commands"] = commands
    svc = _Svc(recipe, app=app)
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink is not None
        assert "commands" not in document_plane_report(svc)
        assert [record for record in caplog.records if "наблюдатели команд выключены" in record.getMessage()] == []
    finally:
        _close(svc)


def test_reload_observe_false_is_visible_and_logged_once(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    svc = _Svc(recipe)
    layers = process_observability_layers(svc)
    layers.session = {"commands": {"observe": False}}
    with caplog.at_level(logging.WARNING):
        apply_observability_layers(layers, command=svc.command_manager, origin="test:reload")

    lines = [record.getMessage() for record in caplog.records if "наблюдатели команд выключены" in record.getMessage()]
    assert len(lines) == 1
    assert document_plane_report(svc)["commands"] == {
        "observe": False,
        "protected_journals": ["command_refusal"],
    }


def test_failed_observe_switch_does_not_claim_disabled(
    recipe: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _Svc(recipe, app={"documents": resolve_journal_config(_l1(), None), "commands": {"observe": False}})

    def refuse(_enabled: bool) -> None:
        raise RuntimeError("switch refused")

    monkeypatch.setattr(svc.command_manager, "set_observers_enabled", refuse)
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink is not None
        assert "commands" not in document_plane_report(svc)
        assert len([text for text in svc.warnings if "commands.observe не применён" in text]) == 1
    finally:
        _close(svc)


# -- hazard 1.5m-fix: то, что приёмка не ловит ----------------------------------


def test_l1_rows_are_not_voiced_again_only_new_row_is(recipe: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Решение лида: голос и documents_rejected — только строки, которых нет в L1; stats() несёт все."""
    app = {"documents": resolve_journal_config(_l1(), {"config": {"default_storage": "other"}})}
    svc = _Svc(recipe, app=app, base={"documents": {"factory": ""}})
    with caplog.at_level(logging.WARNING):
        sink = _boot(svc)
    try:
        assert sink is not None, svc.warnings
        lines = [text for text in svc.warnings if "отказ слоя recipe" in text]
        assert len(lines) == 1, lines
        assert "поле factory" in lines[0]
        assert sink.stats()["rejected_overrides"] == [
            _rejected("default_storage", layer="recipe"),
            _rejected("factory", layer="recipe"),
        ]
        assert sink.passport("command_refusal")["protected"] is True
    finally:
        _close(svc)


def test_reload_returns_only_rows_new_against_l1(recipe: Path) -> None:
    app = {"documents": resolve_journal_config(_l1(), {"config": {"default_storage": "other"}})}
    svc = _Svc(recipe, app=app, base={"documents": {"config": {"default_storage": "other"}}})
    sink = _boot(svc)
    BuiltinCommands(svc)._register_observability_commands()
    try:
        assert sink is not None, svc.warnings
        assert [text for text in svc.warnings if "отказ слоя" in text] == []
        _companion(recipe, {"factory": ""})

        answer = svc.command_manager.handle_command(
            {"command": "config.reload", "data": {"observability_recipe_reload": True}}
        )

        assert answer["success"] is True, answer
        assert answer["documents_rejected"] == [_rejected("factory"), _rejected("default_storage")]
    finally:
        _close(svc)


def test_resolve_layers_does_not_change_inputs() -> None:
    app = resolve_journal_config(_l1(), {"config": {"default_storage": "other"}})
    overlay = {"factory": "", "config": {"journals": {"command_refusal": {"protected": False}}}}
    app_before, overlay_before = copy.deepcopy(app), copy.deepcopy(overlay)

    result = _resolve_layers(app, overlay, "companion")

    assert app == app_before
    assert overlay == overlay_before
    result["config"]["rejected_overrides"][0]["layer"] = "CHANGED"
    assert app["config"]["rejected_overrides"][0]["layer"] == "recipe"


def test_resolve_layers_keeps_l1_rows_first_and_does_not_repeat_full_duplicates() -> None:
    app = resolve_journal_config(_l1(), {"config": {"default_storage": "other"}})

    result = _resolve_layers(app, {"config": {"default_storage": "other"}, "factory": ""}, "recipe")

    assert result["config"]["rejected_overrides"] == [
        _rejected("default_storage", layer="recipe"),
        _rejected("factory", layer="recipe"),
    ]


def test_resolve_layers_without_refusals_has_no_rows_key() -> None:
    result = _resolve_layers(resolve_journal_config(_l1(), None), {"config": {"node": "line1"}}, "runtime")

    assert "rejected_overrides" not in result["config"]
    assert result["config"]["node"] == "line1"


def test_factory_attribute_is_the_policy_function() -> None:
    assert make_journal_sink.resolve_layers is _resolve_layers


@pytest.mark.parametrize("path", ["", "   ", "a:b:c", "Services.journal.wiring:no_such_name", 5, b"x"])
def test_is_journal_factory_never_raises(path: Any) -> None:
    assert _bounded(lambda: is_journal_factory(path)) is False


def test_wrapper_that_drops_attribute_is_not_protected() -> None:
    """README: обёртка без ``functools.wraps`` атрибута не несёт — она не журнал и политики не получает."""

    @functools.wraps(make_journal_sink, updated=())
    def no_dict(config: dict) -> Any:
        return make_journal_sink(config)

    assert getattr(no_dict, "resolve_layers", None) is None
