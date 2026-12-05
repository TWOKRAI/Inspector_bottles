from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from multiprocess_framework.modules.logger_module.configs import LoggerManagerConfig
from multiprocess_framework.modules.logger_module.core.logger_manager import LoggerManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_companion import (
    compose_over_base,
    load_companion,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    RECIPE_PATH_CONFIG_KEY,
    process_observability_layers,
)


class _CommandManager:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def register_command(self, name, handler, metadata=None, tags=None) -> None:
        self.handlers[name] = handler


class _Svc:
    def __init__(self, logger: LoggerManager, recipe: Path) -> None:
        self.command_manager = _CommandManager()
        self.name = "seg"
        self.logger_manager = logger
        self.error_manager = None
        self.stats_manager = None
        self._config = {RECIPE_PATH_CONFIG_KEY: str(recipe)}

    def get_config(self, key, default=None):
        return self._config.get(key, default)

    def _log_debug(self, msg, **kw) -> None:
        pass

    def _log_info(self, msg, **kw) -> None:
        pass

    def _log_error(self, msg, **kw) -> None:
        pass


with tempfile.TemporaryDirectory(prefix="kimi-1.5m-") as tmp:
    root = Path(tmp)
    recipe = root / "demo.yaml"
    recipe.write_text("name: demo\n", encoding="utf-8")
    logger = LoggerManager(
        config=LoggerManagerConfig(app_name="probe-1.5m", log_directory=str(root), enable_batching=False)
    )
    try:
        svc = _Svc(logger, recipe)
        BuiltinCommands(svc)._register_observability_commands()
        handlers = svc.command_manager.handlers
        reload_result = handlers["config.reload"]({"observability": {"documents": {"factory": ""}}})
        layers = process_observability_layers(svc)
        before_persist = {
            "session": layers.session,
            "resolved_documents": layers.resolve().get("documents"),
        }
        persist_result = handlers["observability.persist"]({})
        companion = load_companion(recipe)
        composed, source = compose_over_base(
            {"documents": {"factory": "Services.journal.wiring:make_journal_sink", "config": {"protected_floor": {}}}},
            recipe,
            "seg",
        )
        print(
            json.dumps(
                {
                    "reload": reload_result,
                    "before_persist": before_persist,
                    "persist": persist_result,
                    "companion": companion,
                    "composed_factory": composed.get("documents", {}).get("factory"),
                    "composed_source": Path(source).name,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
    finally:
        logger.shutdown()
