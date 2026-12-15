"""Управление рецептами: снимки конфигурации, определение формата, миграции, CRUD; сюда — менять рецепты

recipe — управление рецептами (snapshot config-ветвей, detect, миграции, CRUD).

Крыша фреймворка над рецептами. Generic-механизмы; доменные пути и миграции
инжектируются прикладным слоем (ADR-SS-003, ADR-SS-011, ADR-RCP-001).

Публичный API — только через этот модуль и `interfaces.py`.
"""

from .detect import has_top_level_blueprint, is_v3_recipe, nested_blueprint_data
from .file_lock import RecipeLockTimeout, recipe_file_lock
from .format import normalize_recipe_v3_raw
from .interfaces import (
    RecipeEngineProtocol,
    RecipeManagerProtocol,
    StoreProtocol,
)
from .manager import RecipeConflict, RecipeFormatError, RecipeManager
from .migrations import migration, registered_steps, run_chain
from .recipe_engine import RecipeEngine
from .yaml_io import (
    YamlPatchConflict,
    YamlWriteRefused,
    _equal as recipe_values_equal,
    apply_delta,
    update_blueprint_metadata_preserving,
    update_yaml_preserving,
)

__all__ = [
    "RecipeEngine",
    "RecipeManager",
    "RecipeConflict",
    "RecipeFormatError",
    "is_v3_recipe",
    "has_top_level_blueprint",
    "nested_blueprint_data",
    "normalize_recipe_v3_raw",
    "migration",
    "registered_steps",
    "run_chain",
    "update_yaml_preserving",
    "update_blueprint_metadata_preserving",
    "apply_delta",
    "recipe_values_equal",
    "YamlPatchConflict",
    "YamlWriteRefused",
    "recipe_file_lock",
    "RecipeLockTimeout",
    "StoreProtocol",
    "RecipeEngineProtocol",
    "RecipeManagerProtocol",
]
