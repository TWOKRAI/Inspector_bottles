"""ProcessLaunchConfig — base SchemaBase config for launcher processes.

Provides priority, queues, memory, managers overlay, and full build() -> (name, proc_dict).
"""

from __future__ import annotations

import os
from typing import Annotated, Any

from pydantic import Field, StrictBool

from ...data_schema_module import FieldMeta, SchemaBase
from ..types import ProcessPriorityLevel

DEFAULT_QUEUES: dict[str, Any] = {
    "system": {"maxsize": 100},
    "data": {"maxsize": 50},
    # "state": очередь для state.changed отдельно от never-drop
    # system-почты команд. Создаётся ВСЕГДА (аддитивно) — канал {proc}_state и его
    # приём возникают из этого конфига автоматически (process_communication); при
    # OFF в неё просто ничего не кладётся, поведение бит-в-бит. Глубина 8 (не 1 из
    # QoS-профиля _STATE): каждый evict = resync round-trip у клиента, 8 амортизирует
    # burst state.set, не заставляя ресинкать на каждое переполнение.
    "state": {"maxsize": 8},
    # "observability": хвост записей (log.record / observability.record) отдельно от
    # never-drop system-почты (Ф7.3). Создаётся ВСЕГДА — канал {proc}_observability и
    # его приём возникают из этого конфига автоматически (process_communication).
    # Глубина 256 — между сотней system-очереди и 1024 из QoS-профиля: секундный
    # всплеск хвоста переживается, буфером на мегабайты очередь не становится. При
    # переполнении — drop_oldest со счётчиком (потеря видна, но БЕЗ записи в лог:
    # запись о потере записи поехала бы в тот же хвост и усиливала бы шторм).
    "observability": {"maxsize": 256},
}


def class_path_from_type(cls: type) -> str:
    """Get full dotted class path from a type (safe for refactoring)."""
    return f"{cls.__module__}.{cls.__qualname__}"


class ProcessLaunchConfig(SchemaBase):
    """Base process launch config.

    Subclass, set process_name + process_class, override memory/managers_overlay as needed.
    build() returns (name, proc_dict) for SystemLauncher.add_process().
    """

    process_name: Annotated[
        str,
        FieldMeta("Process name", info="Key in launcher / shared registry."),
    ] = "process"

    process_class: Annotated[
        str,
        FieldMeta("Process class", info="Full dotted path to ProcessModule subclass."),
    ] = ""

    priority: str | ProcessPriorityLevel = ProcessPriorityLevel.NORMAL

    protected: Annotated[
        bool,
        FieldMeta(
            "Protected",
            info="always-on процесс: replace_blueprint/hot-apply его НЕ останавливает (gui и т.п.).",
        ),
    ] = False

    run_required: Annotated[
        StrictBool | None,
        FieldMeta("Run required", info="Участие в готовности и run-gate PM. Не задано — обязательный процесс."),
    ] = Field(default=None, exclude_if=lambda value: value is None)

    restart_policy: Annotated[
        dict[str, Any],
        FieldMeta(
            "Restart policy",
            info="Per-process RestartPolicy (enabled/max_retries/backoff_sec/window_sec). "
            "Пусто → глобальная политика ProcessManager. Читает ProcessMonitor._resolve_policy.",
        ),
    ] = {}

    depends_on: Annotated[
        list[str],
        FieldMeta(
            "Depends on",
            info="Имена процессов-апстримов для boot-порядка по readiness (Ф5 3.9). "
            "Пусто → без ограничений. Читает ProcessManagerProcess на boot.",
        ),
    ] = []

    supervision_group: Annotated[
        str,
        FieldMeta(
            "Supervision group",
            info="Имя группы супервизии (OTP, NEW-6b): каскад рестарта по strategy. "
            "Пусто → one_for_one. Читает ProcessMonitor.",
        ),
    ] = ""

    stop_window_s: Annotated[
        Any,
        FieldMeta(
            "Stop window",
            info="Окно стопа процесса, с (Task 1.11): верхний уровень proc_dict, читает ProcessRegistry. "
            "Тип Any — значение идёт сырым (проверка в реестре: годно конечное число > 0). None → окно PM.",
        ),
    ] = None

    stop_wave: Annotated[
        Any,
        FieldMeta(
            "Stop wave",
            info="Волна системного стопа (Task 1.3): верхний уровень proc_dict, читает ProcessRegistry. "
            "Тип Any — значение идёт сырым (годно 'main' или 'last'). None и 'main' в proc_dict не кладутся.",
        ),
    ] = None

    queues: dict[str, Any] | None = None

    log_dir: str | None = None

    workers: Annotated[
        dict[str, Any],
        FieldMeta(
            "Workers",
            info="Конфиг воркеров {name: {class, config, thread}} для спавна при старте.",
        ),
    ] = {}

    executors: Annotated[
        dict[str, dict[str, Any]],
        FieldMeta(
            "Executors",
            info="Именованные исполнители процесса {name: {kind, serial, max_workers, max_pending}} "
            "(ExecutorManager, Task 1.9m). Пусто → исполнителей нет. Остаётся в proc_dict['config'].",
        ),
    ] = {}

    @property
    def memory(self) -> dict[str, Any] | None:
        """SharedMemory layout for proc_dict['memory']. Override in subclass."""
        return None

    def managers_overlay(self) -> dict[str, Any] | None:
        """Fragment to deep-merge over default managers config. Override in subclass."""
        return None

    def _resolve_log_dir(self) -> str:
        """Каталог дерева логов процесса: свой конфиг → env → системный temp.

        Последним рубежом стоит :func:`default_log_base_directory`, а НЕ строка ``"logs"``
        (задача 3.3). Относительная ``"logs"`` резолвится от ``cwd`` того, кто запускает,
        и молчащий конфиг в паре с молчащим env означал «пиши рядом с рабочим каталогом»
        — то есть в дерево репозитория при запуске из корня. Каталог дорос до 467 МиБ,
        и то же самое ждало бы любого встройщика framework в первый день.

        Абсолютный путь из temp не меняет ничего для тех, кто каталог задаёт (прототип
        задаёт всегда, ``system.log_dir``); меняется ровно случай «не задал никто», и
        именно его :mod:`logger_module.core.log_paths` обещает уводить из дерева пакета.
        """
        if self.log_dir:
            return self.log_dir
        env_dir = os.environ.get("MULTIPROCESS_LOG_DIR") or os.environ.get("INSPECTOR_LOG_DIR")
        if env_dir:
            return env_dir
        from multiprocess_framework.modules.logger_module.core.log_paths import (
            default_log_base_directory,
        )

        return str(default_log_base_directory())

    def build(self) -> tuple[str, dict[str, Any]]:
        from .managers_config import (
            ManagersConfig,
            managers_from_log_dir,
            managers_payload_for_proc,
            merge_managers,
        )

        payload = self.model_dump()
        name = str(payload.pop("process_name"))
        class_path = str(payload.pop("process_class"))
        payload.pop("priority", None)
        payload.pop("queues", None)
        payload.pop("log_dir", None)
        # protected выносим на верхний уровень proc_dict — его читает
        # ProcessManagerProcess._get_protected_names (cfg.get("protected")), а не config.
        protected = bool(payload.pop("protected", False))
        # PM читает только явный верхнеуровневый ключ. Отсутствие означает true.
        run_required = payload.pop("run_required", None)
        # restart_policy — на верхний уровень proc_dict (рядом с protected): его
        # читает ProcessMonitor._resolve_policy(cfg.get("restart_policy")). Пустой
        # dict в proc_dict НЕ кладём — иначе меняли бы форму каждого proc_dict;
        # монитор трактует отсутствие как «глобальная политика».
        restart_policy = payload.pop("restart_policy", None) or {}
        # depends_on — на верхний уровень proc_dict (Ф5 3.9): его читает
        # ProcessManagerProcess на boot для порядка старта по readiness. Пустой
        # список НЕ кладём — форму proc_dict не меняем (как restart_policy).
        depends_on = payload.pop("depends_on", None) or []
        # supervision_group (NEW-6b) — на верхний уровень proc_dict (читает ProcessMonitor).
        supervision_group = payload.pop("supervision_group", None) or ""
        # stop_window_s (Task 1.11) — на верхний уровень proc_dict как есть (проверяет реестр PM). None не кладём.
        # Ключ — литерал, не импорт: константа STOP_WINDOW_KEY живёт в process_manager_module/core/stop_budget.py,
        # а импорт оттуда дал бы обратную зависимость слоёв (process_module → process_manager_module).
        stop_window_s = payload.pop("stop_window_s", None)
        # stop_wave (Task 1.3) — на верхний уровень proc_dict сырым (проверяет реестр PM). None и "main" не кладём:
        # форма proc_dict прежняя. Ключ — литерал по той же причине, что у stop_window_s.
        stop_wave = payload.pop("stop_wave", None)
        # workers выносим на верхний уровень proc_dict (читает ProcessModule), не в config.
        workers = payload.pop("workers", None) or {}
        # executors остаётся в config (читает ProcessModule как config["executors"]); пустое значение
        # снимаем — форма proc_dict у процессов без исполнителей прежняя (как restart_policy).
        if not payload.get("executors"):
            payload.pop("executors", None)

        # Очередь "state" ОБЯЗАТЕЛЬНА (Ф6.2: выбор транспорта удалён — state.changed
        # едет только ею). Кастомный `queues` без неё означал бы, что подписчик молча
        # не получает ни одной дельты: у отправителя лишь warning «Queue 'state' not
        # found», у получателя — тишина и вечный стейл. Поэтому не «берём как дали», а
        # домердживаем обязательную очередь, оставляя пользовательские глубины.
        queues = self.queues if self.queues is not None else DEFAULT_QUEUES
        if "state" not in queues:
            queues = {**queues, "state": DEFAULT_QUEUES["state"]}
        # Ф7.3: очередь "observability" обязательна по той же причине, что и "state".
        # Кастомный `queues` без неё означал бы, что записи процесса не доезжают до
        # подписчика вовсе: у отправителя лишь «Queue 'observability' not found», у
        # оператора — пустой хвост при живом процессе. Домердживаем, оставляя
        # пользовательские глубины остальных очередей.
        if "observability" not in queues:
            queues = {**queues, "observability": DEFAULT_QUEUES["observability"]}
        priority = self.priority.value if hasattr(self.priority, "value") else self.priority

        log_dir = self._resolve_log_dir()
        base_managers = managers_payload_for_proc(managers_from_log_dir(log_dir, model_cls=ManagersConfig))
        managers = merge_managers(base_managers, self.managers_overlay())

        proc_dict: dict[str, Any] = {
            "class": class_path,
            "queues": queues,
            "priority": priority,
            "protected": protected,
            "workers": workers,
            "config": payload,
            "managers": managers,
        }
        if run_required is not None:
            proc_dict["run_required"] = run_required
        if restart_policy:
            proc_dict["restart_policy"] = restart_policy
        if depends_on:
            proc_dict["depends_on"] = list(depends_on)
        if supervision_group:
            proc_dict["supervision_group"] = supervision_group
        if stop_window_s is not None:
            proc_dict["stop_window_s"] = stop_window_s
        if stop_wave is not None and not (isinstance(stop_wave, str) and stop_wave == "main"):
            proc_dict["stop_wave"] = stop_wave
        if self.memory is not None:
            proc_dict["memory"] = self.memory
        return name, proc_dict
