# -*- coding: utf-8 -*-
"""health — наблюдаемость отказов процесса (Ф2 Task 2.1).

Публичный API:
- :class:`HealthReporter` — фасад ``ctx.health`` для плагинов;
- :class:`HealthState` — процесс-общий аккумулятор (через :func:`get_or_create_health_state`);
- :func:`publish_health` — публикация в state-дерево (зовёт heartbeat);
- :mod:`.schema` — КОНТРАКТ путей: :func:`health_root`/:func:`health_path`,
  :class:`HealthStatus`, :class:`HealthField`, :data:`HEALTH_FIELDS`;
- :mod:`.codes` — словарь кодов условий и отказов: :data:`FRAMEWORK_CODES`, :func:`is_valid_code`,
  :func:`merge_codes`;
- :mod:`.actions` — форма действия условия ``{command, args, label}`` и её чистая проверка:
  :func:`check_action`, :data:`ACTION_LABEL_MAX`.

Контракт путей стережёт ``tests/test_health_schema.py`` — менять дословно опасно
(волны C 2.4/2.5 пишут ~30 сайтов по этим путям).
"""

from __future__ import annotations

from .actions import ACTION_LABEL_MAX, check_action
from .breaker import (
    DEFAULT_COOLDOWN_SEC,
    DEFAULT_FAIL_THRESHOLD,
    BreakerState,
    CircuitBreaker,
)
from .codes import FRAMEWORK_CODES, is_valid_code, merge_codes
from .link_state import LinkState
from .schema import (
    HEALTH_FIELDS,
    LAST_ERROR_KEYS,
    HealthField,
    HealthStatus,
    LastErrorKey,
    health_path,
    health_root,
)
from .state import (
    BREAKER_COOLDOWN_ENV,
    BREAKER_THRESHOLD_ENV,
    LOG_ONLY_ENV,
    HealthReporter,
    HealthSelfTestError,
    HealthState,
    IHealthReporter,
    get_or_create_health_state,
    publish_health,
)

__all__ = [
    # contract / schema
    "LinkState",
    "HealthStatus",
    "HealthField",
    "LastErrorKey",
    "HEALTH_FIELDS",
    "LAST_ERROR_KEYS",
    "health_root",
    "health_path",
    # primitive
    "HealthState",
    "HealthReporter",
    "IHealthReporter",
    "HealthSelfTestError",
    "get_or_create_health_state",
    "publish_health",
    "LOG_ONLY_ENV",
    # breaker (Task 2.2)
    "CircuitBreaker",
    "BreakerState",
    "BREAKER_THRESHOLD_ENV",
    "BREAKER_COOLDOWN_ENV",
    "DEFAULT_FAIL_THRESHOLD",
    "DEFAULT_COOLDOWN_SEC",
    # коды условий и отказов (F3)
    "FRAMEWORK_CODES",
    "is_valid_code",
    "merge_codes",
    # действие условия (F5)
    "ACTION_LABEL_MAX",
    "check_action",
]
