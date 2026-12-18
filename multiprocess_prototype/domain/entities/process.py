# -*- coding: utf-8 -*-
"""
Process — entity для одного процесса в топологии.

Агрегирует список плагинов (PluginInstance) и метаданные маршрутизации.
plugins хранится как tuple[PluginInstance, ...] для immutability.
chain_targets — кортеж имён процессов-получателей команд в chain-режиме.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field, StrictBool, StrictStr, field_validator, model_validator
from typing_extensions import Annotated, Self

from multiprocess_framework.modules.data_schema_module import FieldMeta, SchemaBase
from multiprocess_framework.modules.logger_module import get_std_logger

from .plugin import PluginInstance
from .worker import WorkerSpec

# Задача 4.3 (Н-10): было `from loguru import logger` — второй писатель мимо разъёма.
# Он не молчал (свой sink в stderr), поэтому запись выглядела доставленной, а до
# файлов плоскости, ротации, троттлинга и ретеншена не доезжала. Вид работает и до
# подъёма LoggerManager (ранний буфер + stdlib-фолбэк), а домен зовут именно рано —
# при разборе рецепта в launch.py.
logger = get_std_logger(__name__)

# Pipeline-routing shorthand-ключи framework-blueprint ProcessConfig (ADR-PM-014, рычаг
# C6a), которых НЕТ среди typed-полей домен-entity Process (chain_targets — уже typed-поле,
# роутинг не нужен; restart_policy — тоже typed-поле, читается framework как typed, не из
# extras). Домен их не типизирует, но ОБЯЗАН складывать в extras, а НЕ в metadata:
# framework читает их из typed-поля/extras (`as_generic_config._pick`,
# `infer_missing_collectors`) и НИКОГДА из metadata. Поэтому shorthand-ключ, свёрнутый
# GUI round-trip'ом в metadata, для бэкенда нем — тихая деградация (явный
# `collector: {mode: fanin}` теряет авторитетность → структурный join). См. ADR-PMM-017 п.5, AU-2.
#
# ОБЯЗАТЕЛЬСТВО СИНХРОНИЗАЦИИ: набор — зеркало `_pick`-ключей ProcessConfig.as_generic_config.
# При добавлении нового `_pick`-ключа в framework — добавить сюда (если он НЕ typed-поле
# домена) ИЛИ typed-полем в Process (как chain_targets/restart_policy), ИЛИ назвать причину
# в `_FLAT_FORM_NOT_ACCEPTED`. Drift-guard: TestExtrasShorthandDriftGuard (domain tests) —
# он читает набор `_pick` из исходника blueprint.py, а не из рукописной копии; копия здесь
# уже разъезжалась дважды (ренейм D4 inspector→collector и два SHM-ключа Ф7 G.4.b).
#
# `inspector` — легаси-имя `collector` (D4): рецепт, написанный до переименования,
# грузится в GUI и обязан пережить round-trip, а не свернуться в metadata.
#
# `stop_window_s` / `stop_wave` — typed-поля ProcessConfig (окно и волна останова,
# framework читает их в blueprint.py через `_pick`: typed-поле или `extras`), домен их
# не типизирует, поэтому они едут через `extras` (C-96).
_EXTRAS_SHORTHAND_KEYS: frozenset[str] = frozenset(
    {"collector", "inspector", "source_target_fps", "io_peek", "stop_window_s", "stop_wave"}
)


class Process(SchemaBase):
    """Типизированное описание процесса в топологии."""

    model_config = ConfigDict(
        frozen=True,
        populate_by_name=True,
        extra="forbid",
    )

    process_name: Annotated[str, FieldMeta("Уникальное имя процесса в топологии")]
    plugins: Annotated[
        tuple[PluginInstance, ...],
        FieldMeta("Цепочка плагинов процесса (в порядке исполнения)"),
    ] = Field(default=())
    workers: Annotated[
        tuple[WorkerSpec, ...],
        FieldMeta(
            "Воркеры (потоки) процесса — конфигурируемые сущности. "
            "ВНИМАНИЕ (RS-7, решение владельца 2026-07-13): поле сохраняется в рецепт, "
            "но ПОКА НЕ влияет на рантайм — доводится до worker_module попутно с C6(e) "
            "(chain использует пул воркеров), см. constructor-master"
        ),
    ] = Field(default=())
    process_class: Annotated[
        str | None,
        FieldMeta("Полный путь класса процесса (используется runtime-лоадером)"),
    ] = None
    priority: Annotated[
        str | None,
        FieldMeta("Приоритет процесса (normal, high, realtime)"),
    ] = None
    target_process: Annotated[
        str | None,
        FieldMeta("Имя целевого процесса для IPC-команд"),
    ] = None
    chain_targets: Annotated[
        tuple[str, ...],
        FieldMeta("Процессы-получатели в chain-топологии"),
    ] = ()
    description: Annotated[
        str | None,
        FieldMeta("Описание процесса (для UI и документации)"),
    ] = None
    protected: Annotated[
        bool,
        FieldMeta("Флаг защиты от удаления из GUI (например, gui-процесс)"),
    ] = False
    run_required: Annotated[
        StrictBool | None,
        FieldMeta("Участие в готовности к запуску (не задано — обязательный процесс)"),
    ] = Field(default=None, exclude_if=lambda value: value is None)
    drain_sources: Annotated[
        list[StrictStr] | None,
        FieldMeta("Источники обязательной покадровой инспекции перед STOP"),
    ] = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("drain_sources", mode="before")
    @classmethod
    def _drain_sources_list(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("drain_sources must be a list of source names")
        return value

    category: Annotated[
        str | None,
        FieldMeta("Категория процесса (для фильтрации в UI)"),
    ] = None
    restart_policy: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Per-process авто-рестарт (enabled/max_retries/backoff_sec/window_sec); пусто → "
            "глобальная политика. Typed-поле по симметрии с ProcessConfig.restart_policy "
            "(ADR-PM-014): framework читает его как typed-поле (as_generic_config), НЕ из "
            "extras/metadata. Без этого поля плоский restart_policy сворачивался бы в "
            "metadata и молча отключал авто-рестарт при boot после GUI round-trip (AU-2/F1)."
        ),
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Passthrough-bag для runtime-телеметрии и прочих opaque-полей. "
            "Не интерпретируется domain-слоем — прозрачно передаётся adapter'ами. "
            "Pipeline-routing shorthand-ключи (inspector/source_target_fps/io_peek/stop_wave/stop_window_s) сюда "
            "НЕ сворачиваются — они едут в extras (framework их из metadata не читает, AU-2)."
        ),
    )
    extras: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Domain-opaque мешок pipeline-routing ключей (inspector/source_target_fps/"
            "io_peek/stop_wave/stop_window_s), которые framework-blueprint читает как typed-shorthand/extras "
            "(симметрия ProcessConfig.extras, ADR-PM-014). Escape-hatch inspector едет "
            "здесь и переживает GUI round-trip авторитетно; в metadata его "
            "infer_missing_collectors игнорирует (ADR-PMM-017 п.5)."
        ),
    )

    # ------------------------------------------------------------------
    # Валидаторы: конвертируем list → tuple для совместимости с YAML
    # ------------------------------------------------------------------

    @model_validator(mode="before")
    @classmethod
    def _fold_extra_into_metadata(cls, data: Any) -> Any:
        """Свернуть плоские неизвестные поля процесса в ``extras``/``metadata``.

        Runnable-топологии и GUI-рецепты задают часть полей плоско. Domain-модель
        их не типизирует, но обязана сохранить БЕЗ ПОТЕРИ ДАННЫХ, чтобы редактор
        открывал любой pipeline, а сериализация переживала round-trip:
          - pipeline-routing shorthand-ключи (``_EXTRAS_SHORTHAND_KEYS``:
            inspector/source_target_fps/io_peek/stop_wave/stop_window_s) → в ``extras`` (framework читает их
            только из typed-поля/extras, НЕ из metadata — AU-2, ADR-PMM-017 п.5);
          - прочие неизвестные ключи (телеметрия и пр.) → в ``metadata`` (passthrough).
        Явные ``extras``/``metadata`` во входе имеют приоритет над свёрнутыми
        одноимёнными ключами (симметрия conflict-warning ``ProcessConfig._pick``).
        """
        if not isinstance(data, dict):
            return data
        metadata_data = data.get("metadata")
        if isinstance(metadata_data, dict) and "drain_sources" in metadata_data:
            raise ValueError("use drain_sources or extras.drain_sources, not metadata")
        extras_data = data.get("extras")
        if "drain_sources" in data and isinstance(extras_data, dict) and "drain_sources" in extras_data:
            if data["drain_sources"] != extras_data["drain_sources"]:
                raise ValueError("conflicting drain_sources and extras.drain_sources")
        # known — сами typed-поля модели (ключи model_fields == ключи YAML, без alias):
        # новое поле добавлять сюда не нужно. Проверяем принадлежность напрямую по
        # model_fields, без аллокации set до раннего return (F4-perf).
        fields = cls.model_fields
        unknown = {k: v for k, v in data.items() if k not in fields}
        if not unknown:
            return data
        result = {k: v for k, v in data.items() if k in fields}
        extras = dict(result.get("extras") or {})
        metadata = dict(result.get("metadata") or {})
        for key, value in unknown.items():
            bag = extras if key in _EXTRAS_SHORTHAND_KEYS else metadata
            if key in bag and bag[key] != value:
                # Явные extras/metadata имеют приоритет — предупреждаем о конфликте
                # с одноимённым плоским ключом (симметрия Fable LOW-5 в ProcessConfig).
                # f-строка, а не отложенное форматирование: у loguru плейсхолдер `{}`,
                # у вида — stdlib-стиль `%s`, и прямой перенос вызова оставил бы в
                # тексте шесть неподставленных `{}`. Одна собранная строка снимает
                # вопрос стиля целиком.
                bag_name = "extras" if bag is extras else "metadata"
                process_name = data.get("process_name", "?")
                logger.warning(
                    f"Process[{process_name}]: плоский '{key}'={value!r} конфликтует "
                    f"с явным {bag_name}['{key}']={bag[key]!r} — "
                    "сохранено явное значение (приоритет)."
                )
            bag.setdefault(key, value)
        if extras:
            result["extras"] = extras
        if metadata:
            result["metadata"] = metadata
        return result

    @field_validator("plugins", mode="before")
    @classmethod
    def _coerce_plugins_to_tuple(cls, v: Any) -> tuple[PluginInstance, ...]:
        """Преобразует list[dict | PluginInstance] → tuple[PluginInstance, ...].

        Нужно потому что YAML/JSON не различают tuple и list.
        """
        if isinstance(v, (list, tuple)):
            items: list[PluginInstance] = []
            for item in v:
                if isinstance(item, dict):
                    items.append(PluginInstance.from_dict(item))
                elif isinstance(item, PluginInstance):
                    items.append(item)
                else:
                    # Попытка валидации через Pydantic
                    items.append(PluginInstance.model_validate(item))
            return tuple(items)
        return v  # type: ignore[return-value]

    @field_validator("workers", mode="before")
    @classmethod
    def _coerce_workers_to_tuple(cls, v: Any) -> tuple[WorkerSpec, ...]:
        """Преобразует list[dict | WorkerSpec] → tuple[WorkerSpec, ...].

        Нужно потому что YAML/JSON не различают tuple и list.
        """
        if isinstance(v, (list, tuple)):
            items: list[WorkerSpec] = []
            for item in v:
                if isinstance(item, dict):
                    items.append(WorkerSpec.from_dict(item))
                elif isinstance(item, WorkerSpec):
                    items.append(item)
                else:
                    items.append(WorkerSpec.model_validate(item))
            return tuple(items)
        return v  # type: ignore[return-value]

    @field_validator("chain_targets", mode="before")
    @classmethod
    def _coerce_chain_targets_to_tuple(cls, v: Any) -> tuple[str, ...]:
        """Преобразует list → tuple для chain_targets."""
        if isinstance(v, list):
            return tuple(v)
        return v  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Сериализация
    # ------------------------------------------------------------------

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Создать Process из словаря (поддерживает list плагинов из YAML)."""
        return cls.model_validate(data)

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать в dict (tuple → list для JSON/YAML совместимости)."""
        return self.model_dump(mode="json")
