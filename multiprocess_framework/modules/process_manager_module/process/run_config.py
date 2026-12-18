# -*- coding: utf-8 -*-
"""Ключи работы системы в конфиге PM одной моделью (Task 2.7 S3b1, ADR-PMM-049).

``RunConfig`` — единая модель конфигурации работы PM и сроков инспекции. PM читает значение через
``run_config_value`` (годное значение
или умолчание + признак «негодно»); прототип наследует модель (``SystemConfig(RunConfig)``), а не копирует поля.

Чистый модуль без IO: часов, логгера и процессов нет.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StrictBool

from ...data_schema_module import SchemaBase, read_field

#: Положительное конечное число; ``strict`` — ``True`` и ``"2"`` не проходят (``PositiveFloat`` их пропускает).
type _PositiveSeconds = Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)]


class RunConfig(SchemaBase):
    """Ключи работы PM, включая сроки запуска и подтверждения обязательной инспекции."""

    run_gate: StrictBool = False
    run_autostart: StrictBool = False
    run_stop_timeout_s: _PositiveSeconds = 10.0
    run_restart_grace_s: _PositiveSeconds = 30.0
    run_start_timeout_s: _PositiveSeconds = 10.0
    run_inspection_timeout_s: _PositiveSeconds = 5.0


#: Имена ключей ``RunConfig`` в порядке полей.
RUN_CONFIG_KEYS: tuple[str, ...] = tuple(RunConfig.model_fields)


def run_config_value(key: str, raw: object) -> tuple[object, bool]:
    """Значение ключа ``RunConfig`` из сырого конфига: ``(значение, годно)``; не бросает на негодном значении.

    ``raw is None`` (ключа нет) -> ``(умолчание поля, True)``; годное -> ``(значение, True)``; негодное ->
    ``(умолчание поля, False)``. Значение входа в результат и в сообщения не попадает (ADR-PMM-044 п.1).
    Ключ не из ``RUN_CONFIG_KEYS`` — ошибка вызывающего (``KeyError``).

    Обёртка над общим читателем ``read_field`` (JIW v4): ``None`` у ключей PM значит «ключа нет» и
    проверяется до читателя; судья — тот же вызов ``model_validate``, что был здесь раньше.
    """
    if raw is None:
        return RunConfig.model_fields[key].default, True
    value, reason = read_field(RunConfig, key, raw)
    return value, reason is None
