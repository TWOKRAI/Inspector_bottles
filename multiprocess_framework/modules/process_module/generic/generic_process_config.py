"""GenericProcessConfig + PluginConfig — конфигурация для GenericProcess.

PluginConfig — базовый SchemaBase для конфига одного плагина.
GenericProcessConfig — ProcessLaunchConfig с list[dict] плагинов.

Dict at Boundary: plugins хранятся как list[dict] (model_dump()),
потому что proc_dict пересекает границу процессов.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal

from pydantic import ConfigDict, Field, model_validator

from ...data_schema_module import FieldMeta, SchemaBase, register_schema
from ..configs.process_launch_config import ProcessLaunchConfig
from .collector_registry import COLLECTOR_CONFIG_KEY, LEGACY_COLLECTOR_CONFIG_KEY


@register_schema("PluginConfigV1")
class PluginConfig(SchemaBase):
    """Базовый конфиг одного плагина.

    Наследники добавляют plugin-specific поля.
    plugin_class + plugin_name — обязательные для GenericProcess.

    extra="allow" — YAML-поля регистра (h_min, camera_id и т.п.)
    сохраняются в __pydantic_extra__ и доступны через register_bindings
    для вычисления memory при построении topology.
    """

    model_config = ConfigDict(
        extra="allow",
        validate_assignment=True,
        populate_by_name=True,
    )

    plugin_class: Annotated[
        str,
        FieldMeta("Plugin class", info="Dotted path к классу ProcessModulePlugin."),
    ] = ""

    plugin_name: Annotated[
        str,
        FieldMeta("Plugin name", info="Уникальное имя плагина внутри процесса."),
    ] = ""

    category: Annotated[
        str,
        FieldMeta("Category", info="source | processing | output"),
    ] = ""

    # Привязка к register-классам. Плагины с runtime-параметрами
    # переопределяют: register_bindings = [MyRegisters]
    register_bindings: ClassVar[list[type[SchemaBase]]] = []

    @property
    def memory(self) -> dict[str, Any] | None:
        """SHM layout для этого плагина. Override в наследниках."""
        return None


@register_schema("GenericProcessConfigV1")
class GenericProcessConfig(ProcessLaunchConfig):
    """ProcessLaunchConfig для GenericProcess.

    plugins — список dict'ов (PluginConfig.model_dump()).
    GenericProcess читает их в _init_application_threads().
    """

    process_class: str = "multiprocess_framework.modules.process_module.generic.generic_process.GenericProcess"

    plugins: Annotated[
        list[dict[str, Any]],
        FieldMeta("Plugins", info="Список конфигов плагинов (dict)."),
    ] = []

    # --- Phase 5: Data Pipeline config ---

    # H12: the recipe declares terminal dependencies. The assembler marks their sources.
    drain_sources: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    drain_source: bool = Field(default=False, exclude_if=lambda value: not value)
    drain_targets: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)

    chain_targets: Annotated[
        list[str],
        FieldMeta("Chain targets", info="Default routing targets после pipeline (Q1)."),
    ] = []

    queue_size: Annotated[
        int,
        FieldMeta("Queue size", info="Размер internal chain_queue.", min=1, max=1024),
    ] = 64

    collector: Annotated[
        dict[str, Any],
        FieldMeta(
            "Коллектор",
            info="Режим корреляции DataReceiver: {mode: fanin|join, inputs, primary, "
            "timeout_sec, ...}. Легаси-имя ключа 'inspector' принимается на входе (D4).",
        ),
    ] = {}

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_collector_key(cls, data: Any) -> Any:
        """Принять proc_dict, собранный до D4: ключ ``inspector`` → ``collector``.

        Симметрично ``ProcessConfig``: proc_dict пересекает границу процессов, и
        записанный старой сборкой словарь обязан подниматься новой. Явный
        ``collector`` приоритетнее — иначе легаси молча перекрывал бы канон.
        """
        if isinstance(data, dict) and LEGACY_COLLECTOR_CONFIG_KEY in data:
            legacy = data.get(LEGACY_COLLECTOR_CONFIG_KEY)
            if legacy and not data.get(COLLECTOR_CONFIG_KEY):
                data = dict(data)
                data[COLLECTOR_CONFIG_KEY] = legacy
                data.pop(LEGACY_COLLECTOR_CONFIG_KEY, None)
        return data

    io_peek: Annotated[
        dict[str, Any],
        FieldMeta(
            "io-debug",
            info="Сводка in/out плагинов в дерево (io-debug панель): {enabled, rate_hz, head_len}",
        ),
    ] = {}

    lag_alert_threshold_sec: Annotated[
        float,
        FieldMeta("Lag alert threshold", info="Backpressure alert порог (Q6).", min=0.1),
    ] = 2.0

    source_target_fps: Annotated[
        float,
        FieldMeta("Source target FPS", info="Целевой FPS для source-плагинов.", min=1.0),
    ] = 25.0

    error_max_consecutive_fails: Annotated[
        int,
        FieldMeta("Error max fails", info="Circuit breaker порог (Q7).", min=1),
    ] = 5

    error_auto_reset_sec: Annotated[
        float,
        FieldMeta("Error auto-reset", info="Auto-reset circuit breaker (Q7).", min=1.0),
    ] = 60.0

    error_critical_plugins: Annotated[
        list[str],
        FieldMeta("Critical plugins", info="Имена критических плагинов (Q7)."),
    ] = []

    # --- Ф7 G.4.b/G.7: SHM-кольцо процесса-владельца (per-camera, из рецепта) ---

    frame_ring_depth: Annotated[
        int,
        FieldMeta(
            "Frame ring depth",
            info="Глубина SHM-кольца кадров ЭТОГО owner'а (per-camera, Ф7 G.4.b). "
            "0 = не задана → DEFAULT_FRAME_RING_DEPTH (8, Task 4.7c; без гейта FW_QOS_PROFILES). "
            "От глубины кольца писателя считается бюджет «в полёте» получателей "
            "в КАДРАХ (B = глубина - 2; lag <= B - 2, транзит измеряется). "
            "В рецепте — extras.frame_ring_depth.",
            min=0,
        ),
    ] = 0

    data_queue_maxsize: Annotated[
        int,
        FieldMeta(
            "Потолок памяти data-очереди",
            info="Потолок памяти IPC data-очереди процесса (Task 4.7c): 0 = 50 (дефолт при "
            "регистрации), из топологии НЕ выводится. >0 = явный потолок из рецепта, принимается "
            "как есть (в бюджет кадров не входит). В proc_dict уходит как "
            "queues['data']['maxsize']. В рецепте — extras.data_queue_maxsize.",
            min=0,
        ),
    ] = 0

    inflight_budget: Annotated[
        int,
        FieldMeta(
            "Бюджет кадров в полёте",
            info="Бюджет B = (минимум глубин колец писателей) - 2: сколько кадров получатель "
            "вправе держать «в полёте» (Task 4.7c). Проставляется топологией при сборке. "
            "0 = получатель не за кольцом → транзит не измеряется. Приёмник считает "
            "transit_over_budget, когда глубина IPC-очереди > B - chain_max_lag_items.",
            min=0,
        ),
    ] = 0

    chain_max_lag_items: Annotated[
        int,
        FieldMeta(
            "Потолок отставания исполнителя",
            info="Сколько коллекций разрешено держать перед PipelineExecutor. 0 = прежнее "
            "поведение (копим до предела очереди и блокируем приём, Q6). >0 = догоняющий "
            "буфер: держим N свежих, старые выбрасываем со счётом и голосом. Ставится "
            "узлам живого тракта, где ценна свежесть: кадр, обработанный через 30 с, "
            "бесполезен. В рецепте — extras.chain_max_lag_items.",
            min=0,
        ),
    ] = 0

    inbox_stall_s: Any = Field(
        default=None,
        description="Task 2.2e: срок застоя входа и обработки, с (1–600; 0/нет — выключено; "
        "негодное — выключено с WARNING). В рецепте — extras.inbox_stall_s.",
    )

    overflow: Annotated[
        Literal["latest", "every"],
        FieldMeta(
            "Политика переполнения",
            info="latest = прежнее поведение (свежий кадр важнее, лишнее молча выбрасывается). "
            "every = каждый кадр обязан дойти или быть заменён маркером not_inspected "
            "(Task 4.7d). В рецепте — extras.overflow.",
        ),
    ] = "latest"

    cv_threads: Annotated[
        int | None,
        FieldMeta(
            "OpenCV threads",
            info="Число потоков OpenCV (cv2.setNumThreads) ЭТОГО процесса. None = не задано → "
            "runner применяет дефолт 2 (по умолчанию OpenCV берёт все ядра, и N процессов "
            "душат друг друга). В рецепте — extras.cv_threads.",
            min=1,
        ),
    ] = None

    copy_out_targets: Annotated[
        list[str],
        FieldMeta(
            "Copy-out targets",
            info="Имена процессов-потребителей, которые кадр КОПИРУЮТ и release "
            "loan-протокола НЕ шлют (дисплеи/GUI) — исключаются из num_consumers "
            "(Ф7 G.7). Пусто = дефолт framework {'gui'}. В рецепте — "
            "extras.copy_out_targets (мульти-дисплей: display_0/hmi).",
        ),
    ] = []

    @property
    def memory(self) -> dict[str, Any] | None:
        """Агрегация SHM layout из всех плагинов.

        Каждый dict в plugins может содержать поля,
        из которых PluginConfig-наследник формирует memory.
        Но т.к. plugins — list[dict], мы не можем вызвать .memory напрямую.

        Для агрегации используем _plugin_configs — список PluginConfig-инстансов,
        если они были переданы через helper-метод from_plugins().
        """
        if not hasattr(self, "_plugin_memory_cache"):
            return None
        return self._plugin_memory_cache or None

    @classmethod
    def from_plugins(
        cls,
        process_name: str,
        plugin_configs: list[PluginConfig],
        **kwargs: Any,
    ) -> GenericProcessConfig:
        """Создать GenericProcessConfig из списка PluginConfig-объектов.

        Автоматически:
        - Сериализует каждый PluginConfig в dict для plugins
        - Агрегирует memory из всех плагинов
        """
        plugins_dicts = [pc.model_dump() for pc in plugin_configs]

        # Агрегация SHM
        merged_memory: dict[str, Any] = {}
        for pc in plugin_configs:
            mem = pc.memory  # стандартный путь (для плагинов без register)

            # V3_MY_PURE: если есть register_bindings — memory из register
            if hasattr(pc, "register_bindings") and pc.register_bindings:
                extras = getattr(pc, "__pydantic_extra__", None) or {}
                for reg_cls in pc.register_bindings:
                    # Собираем только поля, известные register-классу
                    reg_fields = {k: v for k, v in extras.items() if k in reg_cls.model_fields}
                    reg = reg_cls(**reg_fields)
                    reg_mem = getattr(reg, "memory", None)
                    if callable(reg_mem):
                        reg_mem = reg_mem()
                    if reg_mem:
                        mem = reg_mem

            if mem:
                merged_memory.update(mem)

        instance = cls(
            process_name=process_name,
            plugins=plugins_dicts,
            **kwargs,
        )
        # Кэшируем агрегированную memory
        object.__setattr__(instance, "_plugin_memory_cache", merged_memory)
        return instance

    def build(self) -> tuple[str, dict[str, Any]]:
        """Build proc_dict с плагинами в config['plugins']."""
        name, proc_dict = super().build()
        # plugins уже в payload через model_dump() в super().build(),
        # но нужно убедиться что они в config
        proc_dict["config"]["plugins"] = self.plugins
        # Task 4.7c: data_queue_maxsize — не ключ config, а размер очереди. Забираем из config
        # всегда (форму proc_dict не меняем) и кладём в queues['data'] только если задан >0.
        proc_dict["config"].pop("data_queue_maxsize", None)
        if self.data_queue_maxsize > 0:
            queues = proc_dict["queues"]
            proc_dict["queues"] = {**queues, "data": {**queues.get("data", {}), "maxsize": self.data_queue_maxsize}}
        # Task 4.7c: inflight_budget 0 = «не за кольцом» — как cv_threads, в proc_dict не кладём
        # (форму proc_dict процессов без входа от писателя и golden-снапшоты не меняем).
        if not proc_dict["config"].get("inflight_budget"):
            proc_dict["config"].pop("inflight_budget", None)
        # Task 4.6: незаданный cv_threads в proc_dict не кладём — форму каждого proc_dict
        # (и golden-снапшоты build) не меняем; отсутствие = дефолт 2 в runner'е.
        if proc_dict["config"].get("cv_threads") is None:
            proc_dict["config"].pop("cv_threads", None)
        # Task 2.2e: незаданный inbox_stall_s — тоже вне proc_dict (форма и golden прежние).
        if proc_dict["config"].get("inbox_stall_s") is None:
            proc_dict["config"].pop("inbox_stall_s", None)
        # Task 4.7d-1: overflow пишем ТОЛЬКО при "every" — golden-снапшоты build не меняем.
        if proc_dict["config"].get("overflow") != "every":
            proc_dict["config"].pop("overflow", None)
        return name, proc_dict
