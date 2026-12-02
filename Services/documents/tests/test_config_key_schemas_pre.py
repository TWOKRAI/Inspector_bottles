"""``Pre`` читателя ``read_field``: статическое умолчание у всех полей (задача JIW, слепая приёмка v4.2).

Читатель судит ключ вызовом ``schema_cls.model_validate({key: raw})``, умолчание берёт из ``model_fields[key].default``.
Соседнее поле без умолчания дало бы ``missing`` на ГОДНОМ значении, а ``default_factory`` дал бы ``PydanticUndefined``
вместо умолчания: поэтому условие стражится тестом, а не обещанием (решение лида 2, раздел «v4» спецификации).

Тест живёт в ``Services/documents/tests/``: ему нужны приватные схемы ``Services`` и ``process_module``, а тест
``data_schema_module`` не должен импортировать ``Services``. Схемы берутся по имени ВНУТРИ теста: нет класса —
красный один параметр, а не весь файл на сборе. Ожидаемые имена полей — литералы.
"""

from __future__ import annotations

import importlib

import pytest
from pydantic_core import PydanticUndefined

# (модуль, имя класса, ключ, который обязан быть полем схемы)
_SCHEMAS = [
    pytest.param(
        "multiprocess_framework.modules.process_manager_module.process.run_config",
        "RunConfig",
        "run_gate",
        id="RunConfig",
    ),
    pytest.param(
        "multiprocess_framework.modules.process_module.managers.observability_wiring",
        "_PurgeIntervalSchema",
        "purge_interval_sec",
        id="_PurgeIntervalSchema",
    ),
    pytest.param(
        "Services.documents.wiring",
        "_SyncWaitSchema",
        "sync_busy_timeout_sec",
        id="_SyncWaitSchema",
    ),
]


@pytest.mark.parametrize(("module", "name", "key"), _SCHEMAS)
def test_every_field_has_a_static_default(module, name, key):
    schema = getattr(importlib.import_module(module), name)
    fields = schema.model_fields
    assert key in fields  # непустота: ключ схемы на месте, цикл ниже не вырожден
    without_static_default = [
        field_name
        for field_name, field in fields.items()
        if field.default is PydanticUndefined or field.default_factory is not None
    ]
    assert without_static_default == []
