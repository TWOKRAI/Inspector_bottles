"""BuiltinCommands — встроенные команды ProcessModule через IProcessServices.

- worker.pause_all / worker.resume_all — управление воркерами
- wire.configure / wire.deconfigure — runtime-настройка SHM-каналов
"""

from __future__ import annotations

import builtins
import hashlib
import json
import os
import threading
import warnings
from typing import TYPE_CHECKING, Any

from ...channel_routing_module.observability.store_tap import ORIGIN_ERROR_MANAGER, ORIGIN_FIELD
from ..boundary_safe import _boundary_safe

if TYPE_CHECKING:
    pass


#: Имя потока, который поднимает ``diag.thread_raise`` без ``thread_name``.
#: Оно же приезжает в ``extra.context.thread`` записи плоскости ошибок — то есть
#: это АДРЕС события в сторе, а не украшение.
DIAG_THREAD_NAME = "diag-thread-raise"

#: Предел ожидания потока в ``diag.thread_raise``. Единственный потолок задачи, и
#: он не молчаливый: результат ожидания едет в ответе ключом ``joined``, поэтому
#: «счётчик отстал, потому что не дождались» отличимо от «хук не сработал».
#: Значение — с запасом на порядок: поднять поток, бросить и отработать хук стоит
#: единиц миллисекунд, две секунды покрывают промах планировщика под нагрузкой.
DIAG_JOIN_TIMEOUT_SEC = 2.0


#: Кого команда sink-control имеет право трогать: плоскость → атрибут в services.
#: WHITELIST, а не резолв по наличию метода. После Ф0.6 ``set_sink_enabled``
#: живёт в ``ChannelRoutingManager``, и его унаследовал в том числе
#: ``RouterManager`` — транспорт, а не наблюдаемость. Резолв «любой менеджер с
#: методом» сделал бы message-канал IPC снимаемым одной командой.
_SINK_ADDRESSABLE_MANAGERS = {
    "logger": "logger_manager",
    "error": "error_manager",
    "stats": "stats_manager",
}

#: Плоскость → префикс ключа слоя L3 (Task 5.10.b). Повторяет путь секции в
#: ``ObservabilityConfig``: логгер держит ``channels`` наверху, младшие
#: плоскости — внутри своих секций. Одно снятие — одно написание, иначе сброс
#: и ``persist`` адресовали бы не то, что видно в файле.
#: Механизм смены для аудита наблюдаемости (Task 5.9) — по одному на КОМАНДУ, а
#: не одна строка «команда» на всех: в разборе инцидента первым делом отличают
#: «оператор снял приёмник» от «switch унёс сессию целиком», а обе смены приходят
#: через один и тот же обработчик.
_ORIGIN_RELOAD = "command:config.reload"
_ORIGIN_SWITCH = "switch:broadcast"
_ORIGIN_SINK = "command:observability.sink"
_ORIGIN_PERSIST = "command:observability.persist"
_ORIGIN_TELEMETRY = "command:telemetry.reconfigure"

_SINK_SESSION_PREFIX = {
    "logger": "channels.",
    "error": "errors.channels.",
    "stats": "stats.channels.",
}

#: Метасимволы, при которых имя приёмника читается как УЗОР (Task 5.4).
#: Ровно те, что понимает :mod:`fnmatch`. Имя без них в ветку раскрытия не
#: заходит вовсе — гарантия «точное имя ведёт себя бит-в-бит как прежде» стоит
#: на одном дешёвом вопросе, а не на совпадении логики двух путей (та же форма,
#: что у пустой таблицы правил в Ф2.2).
_SINK_GLOB_METACHARS = "*?["


def _operation_manifest(raw: Any) -> dict[str, str | bool] | None:
    """Публичные поля результата команды. Неполное описание нельзя использовать для привязки."""
    if type(raw) is not dict:
        return None
    mode = raw.get("mode")
    if type(mode) is not str or mode not in ("sync", "async"):
        return None
    result: dict[str, str | bool] = {"mode": mode}
    if mode == "async":
        for field in ("key", "output", "type"):
            value = raw.get(field)
            if type(value) is not str or not value.strip():
                return None
            result[field] = value
    if "order_by" in raw:
        order = raw["order_by"]
        if type(order) is not str or not order.strip():
            return None
        result["order_by"] = order
    if "stop_class" in raw:
        if type(raw["stop_class"]) is not bool:
            return None
        result["stop_class"] = raw["stop_class"]
    return result


def _sink_catalog(target: Any) -> list[str]:
    """Каталог имён приёмников плоскости — множество, по которому раскрывается узор.

    Task 5.4. Каталог собирается из ТРЁХ источников, и ни один поодиночке не полон:

      * реестр каналов — то, что поднято прямо сейчас (адресаты ``disable``);
      * ``config.channels`` — то, что менеджер умеет пересоздать (адресаты
        ``enable``: снятый приёмник из реестра уже ушёл);
      * отметки оператора — имена, снятые командой; они и есть главный адресат
        возврата, а в конфиге младших плоскостей могут не значиться вовсе.

    Каталог называется в отказе при пустом раскрытии: «узор не поймал ничего» без
    перечня искомого отправляет искать опечатку туда, где её нет.
    """
    names: set[str] = set()
    registry = getattr(target, "_channel_registry", None)
    reg_names = getattr(registry, "names", None)
    if callable(reg_names):
        try:
            names.update(str(n) for n in reg_names())
        except Exception:  # noqa: BLE001 — каталог best-effort, как и readback
            pass
    channels = getattr(getattr(target, "config", None), "channels", None)
    if isinstance(channels, dict):
        names.update(str(n) for n in channels)
    disabled = getattr(target, "_sinks_disabled_by_operator", None)
    if isinstance(disabled, set):
        names.update(str(n) for n in disabled)
    return sorted(names)


def _parse_ttl(args: dict) -> tuple[float | None, str | None]:
    """Разобрать параметр ``ttl`` команд наблюдаемости (Task 5.8).

    Returns:
        ``(секунды | None, причина отказа | None)``. ``None`` в первом элементе
        при отсутствии ошибки означает «срок не задан» — то есть взять политику
        слоёв, а НЕ «бессрочно»: бессрочность запрашивается явным ``ttl=0``.
    """
    if "ttl" not in args or args.get("ttl") is None:
        return None, None
    from ..configs.observability_layers import validate_ttl

    try:
        return validate_ttl(args.get("ttl")), None
    except ValueError as exc:
        return None, str(exc)


class _ManagerLookupFailed:
    """Маркер: слот не удалось СПРОСИТЬ (Ф5-добор, блокер З6).

    Не ``None`` и не «пусто»: у потребителя (``_plane_counters``) это два
    РАЗНЫХ факта, и различает он их намеренно (его собственный комментарий:
    «менеджер сломан» и «менеджера нет» — разные вещи, диагностическая команда
    не имеет права прятать отказ диагностируемого).

    ``get_stats`` здесь БРОСАЕТ, и это не трюк ради трюка: у ``_plane_counters``
    уже есть ровно та дорога, по которой отказ доезжает до оператора с
    причиной (``{"error": repr(exc)}``), и маркер въезжает в неё как обычный
    сломанный менеджер — вместо того чтобы заводить второй, параллельный
    словарь причин на этаж выше.
    """

    __slots__ = ("_slot", "_cause")

    def __init__(self, slot: str, cause: BaseException) -> None:
        self._slot = slot
        self._cause = cause

    def get_stats(self) -> dict[str, Any]:
        raise RuntimeError(f"get_manager({self._slot!r}) бросил {self._cause!r}")

    def __repr__(self) -> str:  # pragma: no cover — диагностика
        return f"_ManagerLookupFailed(slot={self._slot!r}, cause={self._cause!r})"


def _safe_get_manager(svc: Any, name: str) -> Any:
    """``svc.get_manager(name)`` — не роняет диагностическую команду (Ф5, ревью-блокер S2).

    ``get_manager`` объявлен ``ObservableMixin`` и обычно безопасен, но не у
    ВСЕХ держателей ``services`` его база инициализирована одинаково —
    воспроизведено на ``ProcessManagerProcess`` (латентный, не связанный с этой
    задачей дефект соседнего процесса): атрибут ``callable``, а вызов бросает
    ``AttributeError: 'ProcessManagerProcess' object has no attribute
    '_registry'``. Диагностика (``introspect.observability``/``config.reload``)
    не имеет права падать из-за состояния СОСЕДНЕГО механизма — тот же довод,
    по которому ``_plane_counters`` глушит отказ ``get_stats()``.

    **Отказ и отсутствие — РАЗНЫЕ возвраты (Ф5-добор, блокер З6).** Первая
    редакция глушила исключение в ``None``, и этажом ниже секция ``observation``
    пропадала из ответа ЦЕЛИКОМ. Воспроизведено:

        вход:     services, чей get_manager бросает AttributeError
        выход:    observability_counters(...).keys() == []  — «плоскости нет»
        контроль: services, чей get_stats бросает →
                  {'observation': {'error': "RuntimeError(...)"}}

    То есть правка S2, чинившая падение команды, взамен сделала отказ
    невидимым — тот самый класс, ради которого написан весь план. Теперь
    возврат — :class:`_ManagerLookupFailed`, и секция остаётся С ПРИЧИНОЙ.

    ``None`` сохранён ровно за «менеджера нет»: держатель без ``get_manager``
    или слот, отдавший ``None``. Это НЕ отказ, и секции у такого процесса
    правильно не быть.
    """
    get_manager = getattr(svc, "get_manager", None)
    if not callable(get_manager):
        return None
    try:
        return get_manager(name)
    except Exception as exc:  # noqa: BLE001 — диагностика не должна падать из-за чужого состояния
        return _ManagerLookupFailed(name, exc)


#: Команды, чьи параметры судятся ПО ТИПАМ до входа в хендлер (Task 2.2, Р-3а).
#:
#: Список **явный**, а не «все команды с контрактом», и это решение владельца
#: (Р-3: (а) провалидированные args только для команд наблюдаемости — против
#: (б) глобального STRICT). Поверхность наблюдаемости — та, куда оператор ходит
#: руками во время инцидента, и цена мусора здесь измерена: `TypeError` вместо
#: отказа на двух командах и стёртый слой L3 на третьей. Остальные команды
#: остаются под прежней warn-мидлварью; расширять охват — отдельное решение с
#: отдельным замером, а не побочный эффект этой задачи.
#:
#: Имена перечислены поимённо, чтобы охват был ВИДЕН и проверяем: тест
#: `test_command_param_types.py` судит каждое имя отсюда живым вызовом, а не
#: чтением списка.
OBSERVABILITY_TYPED_COMMANDS = frozenset(
    {
        "introspect.observability",
        "config.reload",
        "telemetry.reconfigure",
        "observability.sink.enable",
        "observability.sink.disable",
        "observability.sink.tail",
        "logger.sink.enable",
        "logger.sink.disable",
        "logger.sink.tail",
        "log.tail.subscribe",
        "log.tail.unsubscribe",
        "observability.persist",
        "observability.tail.subscribe",
        "observability.tail.unsubscribe",
        "journal.read",
        # journal.journals параметров не имеет и в охват не входит.
        "journal.flush",
        "journal.purge",
        "journal.record",
    }
)

#: Имя журнала от вызывающего в ключе аудита режется: кольцо уходит в ``introspect.observability`` целиком.
_JOURNAL_AUDIT_KEY_CHARS = 256

#: Предел для страницы ``journal.read`` и каталога ``journal.journals``: ``data`` журнала сама вложена до 32 уровней,
#: плюс обёртка страницы. Прочим командам он не нужен — у них предел из ``boundary_safe`` не меняется.
_JOURNAL_PAGE_MAX_DEPTH = 40


class BuiltinCommands:
    """Встроенные команды ProcessModule через IProcessServices.

    - worker.pause_all / worker.resume_all
    - wire.configure / wire.deconfigure
    """

    def __init__(self, services: Any) -> None:
        """
        Args:
            services: объект удовлетворяющий IProcessServices
        """
        self._services = services
        # Трекинг wire middleware (wire_key → (middleware_instance, role))
        self._wire_middlewares: dict[str, tuple] = {}

    def register(self) -> None:
        """Зарегистрировать все встроенные команды."""
        self._register_worker_commands()
        self._register_worker_crud_commands()
        self._register_wire_commands()
        self._register_introspect_commands()
        self._register_journal_commands()
        self._register_catalog_commands()
        self._register_observability_commands()
        self._register_health_commands()
        self._register_relay_commands()
        self._register_routing_commands()
        self._register_message_guards()

    # ========================================================================
    # КОМАНДЫ УПРАВЛЕНИЯ ВОРКЕРАМИ
    # ========================================================================

    def _register_worker_commands(self) -> None:
        """Зарегистрировать worker.pause_all / worker.resume_all."""
        cm = self._services.command_manager
        if not cm:
            _log = getattr(self._services, "_log_debug", None) or getattr(
                self._services, "log_info", lambda m, **kw: None
            )
            _log(
                "command_manager недоступен — встроенные команды воркеров не зарегистрированы",
                module="lifecycle",
            )
            return

        services = self._services

        def pause_all_handler(data=None, **kwargs) -> dict:
            """Поставить все прикладные воркеры на паузу."""
            if not services.worker_manager:
                return {"success": False, "reason": "worker_manager недоступен"}
            services.worker_manager.pause_all_workers(exclude_system=True)
            # Ф6.х.7г: обе плоскости статуса разом (heartbeat И PSR) + enum
            # вместо голого литерала — правило перехода в RUNNING (run()).
            from multiprocess_framework.modules.base_manager.types import ProcessStatus

            services.update_process_state(status=ProcessStatus.PAUSED.value)
            services._current_process_status = ProcessStatus.PAUSED.value
            services._log_info(f"Процесс '{services.name}' переведён в паузу", module="lifecycle")
            return {"success": True, "status": ProcessStatus.PAUSED.value}

        def resume_all_handler(data=None, **kwargs) -> dict:
            """Возобновить все прикладные воркеры."""
            if not services.worker_manager:
                return {"success": False, "reason": "worker_manager недоступен"}
            services.worker_manager.resume_all_workers(exclude_system=True)
            # Ф6.х.7г: см. pause_all_handler — обе плоскости, enum.
            from multiprocess_framework.modules.base_manager.types import ProcessStatus

            services.update_process_state(status=ProcessStatus.RUNNING.value)
            services._current_process_status = ProcessStatus.RUNNING.value
            services._log_info(f"Процесс '{services.name}' возобновлён", module="lifecycle")
            return {"success": True, "status": ProcessStatus.RUNNING.value}

        cm.register_command(
            "worker.pause_all",
            pause_all_handler,
            metadata={"description": "Поставить все прикладные воркеры процесса на паузу"},
            tags=["system"],
        )
        cm.register_command(
            "worker.resume_all",
            resume_all_handler,
            metadata={"description": "Возобновить все прикладные воркеры процесса"},
            tags=["system"],
        )
        services._log_debug(
            "Встроенные команды worker.pause_all/resume_all зарегистрированы",
            module="lifecycle",
        )

    # ========================================================================
    # WORKER CRUD — создание/удаление/настройка отдельных воркеров (IPC из GUI)
    # ========================================================================

    def _register_worker_crud_commands(self) -> None:
        """Зарегистрировать worker.create / remove / update / restart / stop.

        Команды адресуются конкретному процессу-владельцу (target=process_name) и
        приходят через message_processor → CommandManager. Защищённые воркеры
        (message_processor, SYSTEM) нельзя remove/stop/restart/update.
        """
        cm = self._services.command_manager
        if not cm:
            return

        specs = [
            ("worker.create", self._cmd_worker_create, "Создать воркер в процессе"),
            ("worker.remove", self._cmd_worker_remove, "Удалить воркер из процесса"),
            ("worker.update", self._cmd_worker_update, "Перенастроить воркер (приоритет/интервал)"),
            ("worker.restart", self._cmd_worker_restart, "Перезапустить воркер"),
            ("worker.start", self._cmd_worker_start, "Запустить остановленный воркер"),
            ("worker.stop", self._cmd_worker_stop, "Остановить воркер (без удаления)"),
            (
                "worker.drain",
                self._cmd_worker_drain,
                "Дренаж воркера (пауза+дождаться кадра); remove=True → drain→detach→stop",
            ),
        ]
        for name, handler, desc in specs:
            cm.register_command(name, handler, metadata={"description": desc}, tags=["system"])
        self._services._log_debug(
            "Встроенные команды worker.create/remove/update/restart/start/stop/drain зарегистрированы",
            module="lifecycle",
        )

    @staticmethod
    def _merge_args(data, kwargs) -> dict:
        """Слить data-dict и kwargs (паттерн handlers data=None/**kwargs)."""
        args: dict = {}
        if isinstance(data, dict):
            args.update(data)
        args.update(kwargs)
        return args

    def _typed(self, name: str, handler):
        """Обернуть хендлер проверкой типов параметров (Task 2.2, Р-3а).

        Обёртка стоит на РЕГИСТРАЦИИ, а не внутри четырнадцати хендлеров, и это
        главное в решении: место одно, забыть его нельзя, а следующая команда
        наблюдаемости попадает под гарантию добавлением имени в
        :data:`OBSERVABILITY_TYPED_COMMANDS`, а не правкой тела.

        Проверка идёт ДО хендлера, поэтому отказ приходит на нетронутом
        состоянии — то же правило, что у ``ttl`` (5.8) и у содержимого
        телеметрии (2.1). Хендлер получает **приведённые** значения: он читает
        их своим обычным ``_merge_args(data, kwargs)``, ничего не зная о проверке.

        Не в области действия — прямой вызов метода мимо ``CommandManager``
        (``bc._cmd_introspect_observability(...)``): так зовут только три теста,
        и они судят внутренность хендлера, а не командную поверхность. Назвать
        это ограничение важнее, чем закрыть: закрытие потребовало бы проверки
        внутри каждого метода, то есть ровно того размазывания, от которого
        обёртка и уводит.
        """
        if name not in OBSERVABILITY_TYPED_COMMANDS:
            return handler

        from .command_contracts import validated_params

        def _typed_handler(data=None, **kwargs) -> dict:
            params = self._merge_args(data, kwargs)
            coerced, problems = validated_params(name, params)
            if problems:
                return {
                    "success": False,
                    "process": self._services.name,
                    "command": name,
                    "reason": "; ".join(problems),
                }
            return handler(coerced)

        _typed_handler.__name__ = getattr(handler, "__name__", "_typed_handler")
        _typed_handler.__doc__ = getattr(handler, "__doc__", None)
        # Канон и алиас получают РАЗНЫЕ обёртки (каждая знает своё имя — отказ
        # называет ту команду, которую позвали), поэтому тождество объектов
        # больше не годится как признак «одна команда, два имени». Признаком
        # становится `__wrapped__`: под обёртками обязан лежать один метод.
        _typed_handler.__wrapped__ = handler
        return _typed_handler

    def _resolve_worker_target(self, worker_class: str | None, worker_cfg: dict):
        """Создать инстанс воркера и вернуть его target callable (instance.run).

        worker_class=None → generic IdleWorker. Иначе — импорт по dotted-path.
        Возвращает (target, error_reason). target=None при ошибке.
        """
        try:
            if not worker_class:
                from ..generic.idle_worker import IdleWorker

                instance = IdleWorker(process=self._services, config=worker_cfg)
            else:
                import importlib

                module_path, class_name = worker_class.rsplit(".", 1)
                module = importlib.import_module(module_path)
                cls = getattr(module, class_name)
                instance = cls(process=self._services, config=worker_cfg)
            target = getattr(instance, "run", instance)
            return target, None
        except Exception as exc:  # noqa: BLE001 — возвращаем причину наверх
            return None, str(exc)

    def _build_thread_config(self, args: dict):
        """Собрать ThreadConfig из args (priority/execution_mode/worker_type)."""
        from multiprocess_framework.modules.worker_module.core.thread_config import ThreadConfig

        return ThreadConfig.from_dict(
            {
                "priority": str(args.get("priority", "NORMAL")),
                "execution_mode": str(args.get("execution_mode", "loop")),
                "worker_type": str(args.get("worker_type", "application")),
                "restart_on_failure": bool(args.get("restart_on_failure", False)),
                "max_restarts": int(args.get("max_restarts", 3)),
            }
        )

    @staticmethod
    def _build_worker_cfg(args: dict) -> dict:
        """Собрать payload-config воркера (target_interval_ms/execution_mode + extra)."""
        worker_cfg = dict(args.get("config") or {})
        if args.get("target_interval_ms") is not None:
            worker_cfg["target_interval_ms"] = args.get("target_interval_ms")
        worker_cfg.setdefault("execution_mode", str(args.get("execution_mode", "loop")))
        return worker_cfg

    def _cmd_worker_create(self, data=None, **kwargs) -> dict:
        """Создать и запустить воркер. data: worker_name, priority?, execution_mode?,
        target_interval_ms?, worker_class?, config?."""
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}
        if wm.has_worker(name):
            return {"success": False, "reason": f"воркер '{name}' уже существует"}

        worker_cfg = self._build_worker_cfg(args)
        target, err = self._resolve_worker_target(args.get("worker_class"), worker_cfg)
        if target is None:
            return {"success": False, "reason": f"не удалось создать воркер: {err}"}

        thread_config = self._build_thread_config(args)
        ok = wm.create_worker(name, target, thread_config, auto_start=True)
        if ok:
            self._services._log_info(
                f"worker.create: воркер '{name}' создан и запущен (priority={args.get('priority', 'NORMAL')})",
                module="lifecycle",
            )
        return {"success": bool(ok), "worker_name": name}

    def _cmd_worker_remove(self, data=None, **kwargs) -> dict:
        """Удалить воркер (stop + unregister). Защищённые — запрещены."""
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}
        if wm.is_worker_protected(name):
            return {"success": False, "reason": "protected", "worker_name": name}

        ok = wm.remove_worker(name)
        return {"success": bool(ok), "worker_name": name}

    def _cmd_worker_stop(self, data=None, **kwargs) -> dict:
        """Остановить воркер (поток), оставив в реестре. Защищённые — запрещены."""
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}
        if wm.is_worker_protected(name):
            return {"success": False, "reason": "protected", "worker_name": name}

        ok = wm.stop_worker(name)
        return {"success": bool(ok), "worker_name": name}

    def _cmd_worker_drain(self, data=None, **kwargs) -> dict:
        """Ф7 G.8: дренаж воркера (пауза + дождаться текущего кадра) перед detach/stop.

        ``remove=True`` → полная последовательность drain→detach→stop (``drain_and_remove``,
        protected-проверка как у remove/stop). Без ``remove`` — только дренаж (пауза+idle),
        воркер остаётся в реестре (например, safe-точка перед hot-swap рецепта)."""
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}

        raw_timeout = args.get("timeout", 5.0)
        timeout = float(raw_timeout) if isinstance(raw_timeout, (int, float)) else 5.0
        remove = bool(args.get("remove", False))
        if remove:
            if wm.is_worker_protected(name):
                return {"success": False, "reason": "protected", "worker_name": name}
            ok = wm.drain_and_remove(name, timeout=timeout)
        else:
            ok = wm.drain_worker(name, timeout=timeout)
        # H-ревью: ``removed`` — ФАКТ удаления, а не запрошенный флаг (иначе missing worker
        # + remove=True давал removed=True при success=False — ложный сигнал вызывающему).
        return {"success": bool(ok), "worker_name": name, "removed": bool(ok) and remove}

    def _cmd_worker_start(self, data=None, **kwargs) -> dict:
        """Запустить остановленный воркер (поток), не пересоздавая его.

        Старт безопасен — protected-проверка не нужна (в отличие от stop/remove).
        """
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}

        ok = wm.start_worker(name)
        return {"success": bool(ok), "worker_name": name}

    def _cmd_worker_restart(self, data=None, **kwargs) -> dict:
        """Перезапустить воркер. Защищённые — запрещены."""
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}
        if wm.is_worker_protected(name):
            return {"success": False, "reason": "protected", "worker_name": name}

        ok = wm.restart_worker(name)
        return {"success": bool(ok), "worker_name": name}

    def _cmd_worker_update(self, data=None, **kwargs) -> dict:
        """Перенастроить воркер: remove + create с новыми параметрами.

        Защищённый воркер пересоздавать нельзя (теряется IPC-lifeline) → запрет.
        """
        args = self._merge_args(data, kwargs)
        wm = self._services.worker_manager
        if not wm:
            return {"success": False, "reason": "worker_manager недоступен"}

        name = str(args.get("worker_name", "")).strip()
        if not name:
            return {"success": False, "reason": "worker_name обязателен"}
        if wm.is_worker_protected(name):
            return {"success": False, "reason": "protected", "worker_name": name}
        if not wm.has_worker(name):
            return {"success": False, "reason": f"воркер '{name}' не найден"}

        worker_cfg = self._build_worker_cfg(args)
        target, err = self._resolve_worker_target(args.get("worker_class"), worker_cfg)
        if target is None:
            return {"success": False, "reason": f"не удалось пересоздать воркер: {err}"}

        wm.remove_worker(name)
        thread_config = self._build_thread_config(args)
        ok = wm.create_worker(name, target, thread_config, auto_start=True)
        if ok:
            self._services._log_info(
                f"worker.update: воркер '{name}' перенастроен (priority={args.get('priority', 'NORMAL')})",
                module="lifecycle",
            )
        return {"success": bool(ok), "worker_name": name}

    # ========================================================================
    # INTROSPECT COMMANDS — «что у меня есть» (P1, backend-control-mcp)
    # ========================================================================

    def _register_introspect_commands(self) -> None:
        """Зарегистрировать introspect.handlers / registers / status.

        Generic-инструмент диагностики процесса: отвечает «какие приёмники,
        регистры и воркеры у меня есть». Ловит баги вида «нет приёмника
        register_update» (ключа нет в handlers) мгновенно, без драйва GUI.
        Возвращают dict (Dict at Boundary); ответ инициатору едет через
        request-response (P0.5: reply_to_request на generic command-пути).
        """
        cm = self._services.command_manager
        if not cm:
            return

        specs = [
            (
                "introspect.handlers",
                self._cmd_introspect_handlers,
                "Router message-handlers + команды CommandManager процесса",
            ),
            (
                "introspect.registers",
                self._cmd_introspect_registers,
                "Регистры процесса (имена + поля) из RegistersManager",
            ),
            (
                "introspect.status",
                self._cmd_introspect_status,
                "Имя процесса, статус, воркеры (имена + статусы), cv_threads (потоки OpenCV, None без cv2)",
            ),
            (
                "introspect.router_stats",
                self._cmd_introspect_router_stats,
                "Счётчики router'а: sent_ok/received/dropped/errors (дошло ли сообщение)",
            ),
            (
                "introspect.queues",
                self._cmd_introspect_queues,
                "Глубины очередей процесса (backpressure)",
            ),
            (
                "introspect.memory",
                self._cmd_introspect_memory,
                "Инвентарь памяти процесса: SHM/пул/очереди (статистика, чего нет даже у GUI)",
            ),
            (
                "introspect.capabilities",
                self._cmd_introspect_capabilities,
                "Карточка процесса для «контактной книжки»: команды+descriptions, регистры (поля), router-handlers",
            ),
            (
                "introspect.plugins",
                self._cmd_introspect_plugins,
                "Каталог плагинов процесса: зарегистрированные + failed_imports (модули, упавшие на discover)",
            ),
            (
                "introspect.executors",
                self._cmd_introspect_executors,
                "Именованные исполнители процесса (ExecutorManager): тип, источник, владение, рабочие потоки",
            ),
            (
                "introspect.telemetry",
                self._cmd_introspect_telemetry,
                "Readback телеметрийного gate: эффективная publish-секция + per-метрика (enabled, interval)",
            ),
            (
                "introspect.observability",
                self._cmd_introspect_observability,
                "Readback logger/error/stats: пороги и каналы + потери (buffer.dropped_by_channel, errors_to_floor)",
            ),
        ]
        for name, handler, desc in specs:
            cm.register_command(name, self._typed(name, handler), metadata={"description": desc}, tags=["system"])
        self._services._log_debug(
            "Встроенные команды introspect.* зарегистрированы",
            module="lifecycle",
        )

    def _register_journal_commands(self) -> None:
        """Зарегистрировать journal.* — чтение и управление журналом через сток документов.

        Свой метод, а не строка в таблице introspect.*: тот словарь держит сторож.
        """
        cm = self._services.command_manager
        if not cm:
            return

        specs = [
            (
                "journal.read",
                self._cmd_journal_read,
                "Страница журнала процесса: фильтры, курсор, лимит",
            ),
            ("journal.journals", self._cmd_journal_journals, "Каталог журналов и хранилищ процесса"),
            ("journal.flush", self._cmd_journal_flush, "Дожать очереди журналов процесса (timeout до 5 с)"),
            ("journal.purge", self._cmd_journal_purge, "Уборка одного журнала по сроку и потолку паспорта"),
            ("journal.record", self._cmd_journal_record, "Пробная запись в объявленный незащищённый журнал"),
        ]
        for name, handler, desc in specs:
            cm.register_command(name, self._typed(name, handler), metadata={"description": desc}, tags=["system"])
        self._services._log_debug(
            "Встроенные команды journal.* зарегистрированы",
            module="lifecycle",
        )

    def _journal_sink(self) -> Any:
        """Сток документов процесса или ``None``; берётся на каждый вызов, не запоминается."""
        from ..managers.observability_wiring import DOCUMENT_SINK_ATTR

        return getattr(self._services, DOCUMENT_SINK_ATTR, None)

    def _journal_reply(self, sink: Any, response: dict) -> dict:
        """Дописать в ответ ``journal.*`` ключи ``process`` / ``boot`` / ``config_rev``.

        Значения — из ``sink.stats()``. Стока или ``stats`` нет, он бросил, вернул не dict,
        значение не ``str`` — по этому ключу умолчание: имя процесса, ``""``, ``""``.
        Сбой ``stats`` статуса ответа не меняет.
        """
        from ..managers.observability_wiring import _process_warn

        found: dict = {}
        stats = getattr(sink, "stats", None)
        if callable(stats):
            try:
                result = stats()
                if isinstance(result, dict):
                    found = result
            except Exception as exc:  # noqa: BLE001 — ответ команды важнее подписи под ним
                _process_warn(self._services, f"[journal] stats стока не отдал process/boot/config_rev: {exc!r}")
        for key, default in (("process", self._services.name), ("boot", ""), ("config_rev", "")):
            value = found.get(key)
            response[key] = value if isinstance(value, str) else default
        return response

    def _journal_refusal(self, sink: Any, reason: str) -> dict:
        return self._journal_reply(sink, {"status": "error", "reason": reason})

    def _journal_failed(self, sink: Any, command: str, exc: Exception) -> dict:
        """Метод стока бросил: WARNING и именованный отказ ``journal_failed``."""
        from ..managers.observability_wiring import _process_warn

        _process_warn(self._services, f"[journal] {command} не выполнен: {exc!r}")
        return self._journal_refusal(sink, "journal_failed")

    def _journal_unavailable(self, sink: Any, *methods: str) -> str:
        """Причина отказа до разбора аргументов или ``""``: нет стока, нет метода."""
        if sink is None:
            return "journal_not_wired"
        if not all(callable(getattr(sink, method, None)) for method in methods):
            return "unsupported"
        return ""

    def _journal_audit(self, command: str, journal: str, reason: str = "") -> None:
        """След изменяющей команды в аудите наблюдаемости; ``reason`` пуст — успех."""
        from ..configs.observability_audit import ACTION_JOURNAL
        from ..configs.observability_layers import process_observability_layers

        process_observability_layers(self._services).audit.record(
            ACTION_JOURNAL,
            origin=f"command:{command}",
            key=journal[:_JOURNAL_AUDIT_KEY_CHARS],
            ok=not reason,
            error=reason or None,
            op=command,
        )

    def _cmd_journal_read(self, data: dict | None = None, **kwargs: Any) -> dict:
        """``journal.read``: отдать страницу журнала из стока документов процесса.

        Сток читается структурно (``read``), без импорта сервиса. Запрос уходит в
        ``read`` без транспортного ``correlation_id``; прочие ключи не отбираются —
        неизвестный отклоняет сам журнал (``bad_query``).

        Успех — ``{**page, "status": "ok"}``, и при ``page["error"]`` тоже. Отказ —
        ``status="error"`` с ``reason``: ``journal_not_wired`` (в том числе сток без
        ``read`` или без ``journals``: голое хранилище читать мимо журнала нельзя) /
        ``journal_failed`` / ``bad_page``. Любой ответ несёт
        ``process`` / ``boot`` / ``config_rev``.
        """
        query = {key: value for key, value in self._merge_args(data, kwargs).items() if key != "correlation_id"}
        sink = self._journal_sink()
        read = getattr(sink, "read", None)
        if not callable(read) or not callable(getattr(sink, "journals", None)):
            return self._journal_refusal(sink, "journal_not_wired")
        try:
            page = read(query)
            if not isinstance(page, dict):
                return self._journal_refusal(sink, "bad_page")
            # Приведение к переносимому виду — тоже под try: чужой ``repr`` вправе бросить.
            response = {**_boundary_safe(page, max_depth=_JOURNAL_PAGE_MAX_DEPTH), "status": "ok"}
        except Exception as exc:  # noqa: BLE001 — отказ чтения называется, а не роняет команду
            return self._journal_failed(sink, "journal.read", exc)
        return self._journal_reply(sink, response)

    def _cmd_journal_journals(self, data: dict | None = None, **kwargs: Any) -> dict:
        """``journal.journals``: каталог ``sink.journals()`` плюс ``status="ok"``.

        Отказы: ``journal_not_wired`` / ``unsupported`` / ``journal_failed`` (бросил или не dict).
        """
        sink = self._journal_sink()
        reason = self._journal_unavailable(sink, "journals")
        if reason:
            return self._journal_refusal(sink, reason)
        try:
            catalog = sink.journals()
            if not isinstance(catalog, dict):
                raise TypeError(f"journals вернул {type(catalog).__name__}")
            response = {**_boundary_safe(catalog, max_depth=_JOURNAL_PAGE_MAX_DEPTH), "status": "ok"}
        except Exception as exc:  # noqa: BLE001 — отказ называется, а не роняет команду
            return self._journal_failed(sink, "journal.journals", exc)
        return self._journal_reply(sink, response)

    def _cmd_journal_flush(self, data: dict | None = None, **kwargs: Any) -> dict:
        """``journal.flush {"timeout": 0<t≤5, умолч. 2.0}`` → ``written`` / ``lost`` / ``pending``.

        Верхняя граница обязательна: команда ждёт на потоке, который её исполняет.
        Отказы: ``journal_not_wired`` / ``unsupported`` / ``bad_params`` / ``journal_failed``.
        """
        sink = self._journal_sink()
        reason = self._journal_unavailable(sink, "flush")
        if reason:
            return self._journal_refusal(sink, reason)
        timeout = self._merge_args(data, kwargs).get("timeout", 2.0)
        # NaN не проходит ни одно сравнение, поэтому условие записано через ``not``.
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 5:
            return self._journal_refusal(sink, "bad_params")
        try:
            outcome = sink.flush(timeout=timeout)
            counts = {key: _boundary_safe(outcome[key]) for key in ("written", "lost", "pending")}
        except Exception as exc:  # noqa: BLE001 — отказ называется, а не роняет команду
            return self._journal_failed(sink, "journal.flush", exc)
        return self._journal_reply(sink, {"status": "ok", **counts})

    def _cmd_journal_purge(self, data: dict | None = None, **kwargs: Any) -> dict:
        """``journal.purge {"journal": имя}`` → ``purge_expired(journal=имя)``, ``removed``.

        Без непустого имени — ``bad_params``: вызов уборки без имени убрал бы все
        журналы, а опечатка в ключе или ``null`` дали бы ровно такой вызов.
        Прочие отказы: ``journal_not_wired`` / ``unsupported`` (у стока нет ``journals``
        или ``purge_expired``) / ``journal_failed``.
        """
        sink = self._journal_sink()
        # ``journals`` отличает журнал от голого стока документов: у того есть свой
        # старый ``purge_expired(now=None)``, и ``journal=`` он не принимает.
        reason = self._journal_unavailable(sink, "journals", "purge_expired")
        if reason:
            return self._journal_refusal(sink, reason)
        journal = self._merge_args(data, kwargs).get("journal")
        if not isinstance(journal, str) or not journal:
            return self._journal_refusal(sink, "bad_params")
        try:
            removed = int(sink.purge_expired(journal=journal))
        except Exception as exc:  # noqa: BLE001 — отказ называется, а не роняет команду
            self._journal_audit("journal.purge", journal, "journal_failed")
            return self._journal_failed(sink, "journal.purge", exc)
        self._journal_audit("journal.purge", journal)
        return self._journal_reply(sink, {"status": "ok", "journal": journal, "removed": removed})

    def _cmd_journal_record(self, data: dict | None = None, **kwargs: Any) -> dict:
        """``journal.record {"journal", "event"="diag", "summary"=""}`` → ``seq``.

        Пишет только в объявленный паспортом незащищённый журнал; ``origin`` всегда
        ``backend_ctl`` — ``origin`` / ``author`` из запроса не читаются. Отказы:
        ``journal_not_wired`` / ``unsupported`` / ``bad_params`` / ``undeclared`` /
        ``protected`` / ``not_written`` (``record`` вернул 0) / ``journal_failed``.
        """
        sink = self._journal_sink()
        reason = self._journal_unavailable(sink, "journals", "record")
        if reason:
            return self._journal_refusal(sink, reason)
        args = self._merge_args(data, kwargs)
        journal, event, summary = args.get("journal"), args.get("event", "diag"), args.get("summary", "")
        if not isinstance(journal, str) or not journal or not isinstance(event, str) or not isinstance(summary, str):
            return self._journal_refusal(sink, "bad_params")
        seq = 0
        try:
            info = sink.journals()["journals"].get(journal)
            if info is None or not info["declared"]:
                reason = "undeclared"
            elif info["passport"]["protected"]:
                reason = "protected"
            else:
                seq = int(sink.record(journal, event, summary=summary, origin="backend_ctl"))
                reason = "" if seq else "not_written"
        except Exception as exc:  # noqa: BLE001 — отказ называется, а не роняет команду
            self._journal_audit("journal.record", journal, "journal_failed")
            return self._journal_failed(sink, "journal.record", exc)
        self._journal_audit("journal.record", journal, reason)
        if reason:
            return self._journal_refusal(sink, reason)
        return self._journal_reply(sink, {"status": "ok", "journal": journal, "seq": seq})

    def _register_catalog_commands(self) -> None:
        """Зарегистрировать catalog.plugins — каталог для удалённого GUI (gui-service 1b.2a).

        Отдельно от introspect.*: словарь диагностики держится литералом на 10
        имён (statistics_module A6), а каталог — контракт GUI, не диагностика.
        """
        cm = self._services.command_manager
        if not cm:
            return
        name = "catalog.plugins"
        desc = "Каталог плагинов для GUI: форма регистра (FieldInfo dict) + порты + команды, без plugin-кода"
        cm.register_command(
            name, self._typed(name, self._cmd_catalog_plugins), metadata={"description": desc}, tags=["system"]
        )

    def _cmd_introspect_handlers(self, data=None, **kwargs) -> dict:
        """Приёмники процесса: ключи router event_dispatcher + команды CommandManager.

        P4.4.1 (B2): команды (type=="command", вкл. register_update/process.command/
        state.*) приходят через kind-router → CommandManager → поле ``commands``.
        ``router_handlers`` (event_dispatcher) держит НЕ-командные ключи: события
        (state.changed), heartbeat и т.п. Отсутствие ожидаемого ключа в нужном поле
        = диагноз (находка Этапа 2).
        """
        svc = self._services
        router_handlers: list = []
        router = svc.router_manager
        md = getattr(router, "event_dispatcher", None) if router else None
        if md is not None:
            try:
                router_handlers = [h.get("key") for h in md.get_all_handlers()]
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"event_dispatcher: {exc}"}

        commands: list = []
        cm = svc.command_manager
        if cm is not None:
            try:
                commands = [c.get("key") for c in cm.get_commands()]
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"command_manager: {exc}"}

        return {
            "success": True,
            "process": svc.name,
            "router_handlers": sorted({k for k in router_handlers if k}),
            "commands": sorted({k for k in commands if k}),
        }

    def _cmd_introspect_registers(self, data=None, **kwargs) -> dict:
        """Регистры процесса (имена + поля) из RegistersManager оркестратора.

        Пусто, если у процесса нет плагинов с register_schema — это само по себе
        диагностично (нет регистров → некуда применять register_update, Этап 2).
        """
        svc = self._services
        orchestrator = getattr(svc, "_orchestrator", None)
        rm = getattr(orchestrator, "registers_manager", None) if orchestrator else None
        if rm is None:
            return {
                "success": True,
                "process": svc.name,
                "registers": {},
                "note": "нет RegistersManager (плагины без register_schema)",
            }
        try:
            registers = rm.model_dump_all()
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "reason": f"model_dump_all: {exc}"}
        return {"success": True, "process": svc.name, "registers": registers}

    def _cmd_introspect_status(self, data=None, **kwargs) -> dict:
        """Имя процесса, PID, статус, воркеры (имена + сериализуемые статусы).

        ``pid`` — реальный OS-pid процесса (``os.getpid()`` исполняется ВНУТРИ
        целевого процесса). Честная наблюдаемость для debug-plane и fault-injection
        (Ф3.7): harness читает pid → ``os.kill(pid, SIGKILL)`` для проверки
        авто-рестарта. Аддитивно — прежние поля не тронуты.

        ``cv_threads`` (Task 4.6) — ДЕЙСТВУЮЩЕЕ число потоков OpenCV процесса
        (``cv2.getNumThreads()``), ``None`` — cv2 недоступен.

        ``cpu`` (Task 4.5b) — ``{cores, seconds_total, method}``: ``cores`` — последнее
        показание с тика heartbeat (``None`` — дельты ещё нет), ``seconds_total`` —
        накопленные CPU-секунды, ``method`` — "cycles" | "process_time". Статус
        ``sample()`` НЕ зовёт: дельту ведёт только тик, иначе опрос сдвинул бы окно.
        """
        svc = self._services
        workers: dict = {}
        wm = svc.worker_manager
        if wm is not None:
            try:
                workers = wm.get_all_workers_status()
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"worker_manager: {exc}"}
        # Task 4.6: реально действующее число потоков OpenCV (не рецептное значение —
        # его мог сменить кто угодно после старта). None — cv2 нет в окружении.
        try:
            import cv2

            cv_threads = cv2.getNumThreads()
        except ImportError:
            cv_threads = None
        from ..heartbeat.cpu_clock import process_clock

        clock = process_clock()
        hb = getattr(svc, "_heartbeat", None)
        return {
            "success": True,
            "process": svc.name,
            "pid": os.getpid(),
            "status": getattr(svc, "_current_process_status", "unknown"),
            "workers": workers,
            "cv_threads": cv_threads,
            "cpu": {
                "cores": getattr(hb, "last_cpu_cores", None),
                "seconds_total": round(clock.seconds_total(), 3),
                "method": clock.method,
            },
        }

    def _cmd_introspect_capabilities(self, data=None, **kwargs) -> dict:
        """Карточка процесса для «контактной книжки» (Ф1 Task 1.9, capability manifest v0).

        Свод КОНТРАКТА процесса (не runtime-значений — они в introspect.status/registers):
          - ``commands``: [{name, description, tags}] из CommandManager (metadata.description
            существующих регистраций — новый реестр НЕ вводится);
          - ``registers``: {имя_регистра: [имена_полей]} — только структура, без значений
            (детерминизм дампа: значения волатильны, контракт — нет);
          - ``router_handlers``: НЕ-командные ключи event_dispatcher (события, heartbeat).

        Расширение хоста: если у services есть callable ``capabilities_extra`` —
        его dict вливается в карточку (PM добавляет топологию процессов и каналы).
        Так PM не пере-регистрирует ключ (ExactMatch запрещает дубликаты), а v0
        обходится без блокирующего fan-out внутри PM-хендлера (ответы детей едут
        через тот же message_processor → блокировка была бы дедлоком; свод по
        живым детям собирает driver.capabilities()).
        """
        svc = self._services

        # Ф4.2 шаг 6: реестр контрактов → params_schema команды (форма параметров).
        registry = getattr(svc, "contract_registry", None)

        commands: list = []
        cm = svc.command_manager
        if cm is not None:
            try:
                from .command_contracts import params_schema_of

                for h in cm.get_commands():
                    meta = h.get("metadata") or {}
                    name = h.get("key")
                    entry = {
                        "name": name,
                        "description": str(meta.get("description") or ""),
                        "tags": sorted(h.get("tags") or []),
                    }
                    contract = registry.get(name) if (registry is not None and name) else None
                    if contract is not None:
                        entry["params_schema"] = params_schema_of(contract.schema)
                    operation = _operation_manifest(meta.get("operation"))
                    if operation is not None:
                        entry["operation"] = operation
                    commands.append(entry)
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"command_manager: {exc}"}
        commands = sorted((c for c in commands if c["name"]), key=lambda c: c["name"])

        router_handlers: list = []
        router = svc.router_manager
        md = getattr(router, "event_dispatcher", None) if router else None
        if md is not None:
            try:
                router_handlers = sorted({h.get("key") for h in md.get_all_handlers() if h.get("key")})
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"event_dispatcher: {exc}"}

        registers: dict = {}
        orchestrator = getattr(svc, "_orchestrator", None)
        rm = getattr(orchestrator, "registers_manager", None) if orchestrator else None
        if rm is not None:
            try:
                dump = rm.model_dump_all()
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"model_dump_all: {exc}"}
            for reg_name, fields in (dump or {}).items():
                registers[reg_name] = sorted(fields) if isinstance(fields, dict) else []

        card = {
            "success": True,
            "process": svc.name,
            "commands": commands,
            "router_handlers": router_handlers,
            "registers": registers,
        }

        extra_fn = getattr(svc, "capabilities_extra", None)
        if callable(extra_fn):
            try:
                extra = extra_fn()
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"capabilities_extra: {exc}"}
            if isinstance(extra, dict):
                card.update(extra)
        return card

    def _cmd_introspect_plugins(self, data=None, **kwargs) -> dict:
        """Каталог плагинов ЭТОГО процесса + failed_imports (Ф2.3) + манифест (Ф4.4).

        Отвечает на «куда делся мой плагин»: модуль с опечаткой падает на
        import при discover() и раньше молча исчезал из каталога; теперь он
        в ``failed_imports`` (module_path -> "ExcType: сообщение"). Каталог —
        глобальный singleton per-process (discover выполняется в каждом
        процессе отдельно), поэтому ответ честный для процесса-адресата.

        ``manifest`` (Ф4 Task 4.4) — аддитивное поле рядом с уже существующим
        ``plugins`` (name -> category, НЕ трогаем — обратная совместимость):
        runtime-зеркало статического манифеста плагина (version/api_version/
        category/requires — см. ``ProcessModulePlugin``/``plugins/manifest.py``).
        """
        svc = self._services
        from ..plugins.registry import PluginRegistry

        entries = PluginRegistry.list()
        plugins = {entry.name: entry.category for entry in entries}
        manifest = {
            entry.name: {
                "category": entry.category,
                "version": entry.version,
                "api_version": entry.api_version,
                "requires": list(entry.requires),
            }
            for entry in entries
        }
        failed = PluginRegistry.failed_imports()
        return {
            "success": True,
            "process": svc.name,
            "plugins": dict(sorted(plugins.items())),
            "manifest": dict(sorted(manifest.items())),
            "count": len(plugins),
            "failed_imports": dict(sorted(failed.items())),
        }

    def _cmd_introspect_executors(self, data=None, **kwargs) -> dict:
        """Именованные исполнители ЭТОГО процесса (Task 1.9m, D6): ответ — ``ExecutorManager.describe()``.

        Менеджер берётся атрибутом ``executor_manager`` (не ``_safe_get_manager``: он отдаёт сентинел,
        а не ``None``). Нет менеджера — пустой ответ.
        """
        svc = self._services
        manager = getattr(svc, "executor_manager", None)
        if manager is None:
            return {"success": True, "process": svc.name, "executors": {}, "unavailable": []}
        return {"success": True, "process": svc.name, **manager.describe()}

    def _cmd_catalog_plugins(self, data=None, **kwargs) -> dict:
        """Каталог плагинов для GUI-стороны (Task 1b.2a) — форма регистра БЕЗ plugin-кода.

        Отвечает на «как GUI строит формы параметров, не импортируя Plugins/Services»:
        каждая запись несёт ``register.fields`` — список dict-ов ``FieldInfo.to_dict()``
        (см. ``registers_module/core/field_info.py``), из которых прототип восстанавливает
        поля через ``FieldInfo.from_dict()`` (``RegistersManager.from_catalog``). Тот же
        каталог, что и ``introspect.plugins`` (persistent per-process singleton
        PluginRegistry), но payload-форма — под GUI-потребителя, а не под диагностику;
        ``introspect.plugins`` не тронут (contract-тест на него — байт-в-байт).

        ``rev`` — sha256 payload'а без самого ``rev`` (sort_keys, ensure_ascii=False):
        стабилен между вызовами при неизменном каталоге, меняется при любой правке поля.

        Изоляция по плагину (ревью 1, находка лида): один плохой плагин (регистр без
        pydantic-модели — ``AttributeError`` на ``model_fields``, или любое иное
        исключение при сборке записи) раньше ронял ``json.dumps(payload)`` целиком —
        каталог не возвращал НИ ОДНОГО плагина вместо N-1 рабочих. Каждая запись
        строится в своём ``try/except``; провалившийся плагин уходит в
        ``failed_catalog`` (``{name: "ExcType: сообщение"}``), остальные — как обычно.
        ``FieldInfo.to_dict()`` дополнительно сам JSON-safe по ``default``/``choices``/
        ``meta`` (см. ``field_info.py::_json_safe``) — этот try/except остаётся сеткой
        безопасности для того, что JSON-safety поля не покрывает (сломанный класс).
        """
        from ...registers_module.core.field_info import extract_fields
        from ..plugins.registry import PluginRegistry

        entries = sorted(PluginRegistry.list(), key=lambda e: e.name)

        plugins: list = []
        failed_catalog: dict[str, str] = {}
        for entry in entries:
            try:
                register: dict | None = None
                if entry.register_classes:
                    fields = [
                        fi.to_dict() for fi in extract_fields(entry.name, entry.register_classes[0], entry.category)
                    ]
                    register = {"fields": fields}
                plugin_entry = {
                    "name": entry.name,
                    "category": entry.category,
                    "description": entry.description,
                    "class_path": entry.class_path,
                    "version": entry.version,
                    "api_version": entry.api_version,
                    "requires": list(entry.requires),
                    "inputs": [
                        {"name": p.name, "dtype": p.dtype, "optional": p.optional, "join": p.join, "shape": p.shape}
                        for p in entry.inputs
                    ],
                    "outputs": [
                        {"name": p.name, "dtype": p.dtype, "optional": p.optional, "join": p.join, "shape": p.shape}
                        for p in entry.outputs
                    ],
                    "commands": list(getattr(entry.plugin_class, "commands", {}) or {}),
                    "register": register,
                }
                # Валидировать JSON-safety ДО добавления — сеть поверх FieldInfo.to_dict()
                # (на случай значения, которое не покрыл _json_safe: ни isinstance-ветка,
                # ни str() не гарантированы для абсолютно любого объекта).
                # sort_keys=True — ОБЯЗАТЕЛЬНО, тот же режим, что у rev ниже (ревью 2):
                # dict с несравнимыми ключами (напр. {1: "a", "b": 2}) сериализуется без
                # sort_keys, но валится с TypeError на sort_keys=True — если проверка
                # использует другой режим, чем rev, плохая запись проходит ЭТУ проверку
                # и роняет ОБЩИЙ json.dumps(payload, sort_keys=True) на rev целиком.
                json.dumps(plugin_entry, sort_keys=True, ensure_ascii=False)
            except Exception as exc:  # noqa: BLE001 — один плохой плагин не должен ронять каталог целиком
                failed_catalog[entry.name] = f"{type(exc).__name__}: {exc}"
                continue
            plugins.append(plugin_entry)

        failed = PluginRegistry.failed_imports()
        payload = {
            "success": True,
            "plugins": plugins,
            "failed_imports": dict(sorted(failed.items())),
            "failed_catalog": dict(sorted(failed_catalog.items())),
        }
        rev = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        payload["rev"] = rev
        return payload

    def _cmd_introspect_router_stats(self, data=None, **kwargs) -> dict:
        """Счётчики router'а процесса: отвечает «дошло/ушло/дропнулось ли сообщение».

        Ключевая диагностика на таймауте: sent_ok/received/errors/middleware_dropped
        показывают, добралось ли отправленное и не съела ли его middleware.
        """
        svc = self._services
        router = svc.router_manager
        if router is None or not hasattr(router, "get_stats"):
            return {"success": True, "process": svc.name, "router_stats": {}, "note": "нет router_manager"}
        try:
            stats = router.get_stats()
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "reason": f"get_stats: {exc}"}
        # get_stats() возвращает {"router": {...счётчики...}, ...}; берём router-секцию
        router_stats = stats.get("router", stats) if isinstance(stats, dict) else {}
        result = {"success": True, "process": svc.name, "router_stats": router_stats}
        # 4.5c: описание SHM-колец процесса (роутер без get_ring_info → пусто).
        try:
            ring_info = getattr(router, "get_ring_info", None)
            result["rings"] = ring_info() if callable(ring_info) else []
        except Exception:  # noqa: BLE001 — наблюдаемость не критична
            result["rings"] = []
        # Ф3.1: аддитивно epoch и число применённых refresh из своей PSR-записи
        # (наблюдаемость routing-epoch; driver-обёртка читает только router_stats).
        try:
            sr = getattr(svc, "shared_resources", None)
            psr = getattr(sr, "process_state_registry", None) if sr is not None else None
            pd = psr.get_process_data(svc.name) if psr is not None else None
            meta = getattr(pd, "metadata", None) if pd is not None else None
            if isinstance(meta, dict):
                result["routing_epoch"] = int(meta.get("routing_epoch", 0) or 0)
                result["routing_refresh_applied"] = int(meta.get("routing_refresh_applied", 0) or 0)
        except Exception:  # noqa: BLE001 — наблюдаемость не критична
            pass
        return result

    def _cmd_introspect_observability(self, data=None, **kwargs) -> dict:
        """Плоскости наблюдаемости процесса: что настроено и что уже потеряно.

        Ф0.3. До этой команды счётчики логгера/ошибок/статистики наружу не выходили
        вовсе (``get_stats()`` читали только тесты) — потолок буфера и пол ошибок
        были бы очередным невидимым сигналом. Две секции:

          - ``effective`` — readback конфигурации (пороги скоупов, каталог, активные
            каналы). Та же функция, что отдаёт readback у ``config.reload``;
          - ``counters`` — потери: ``buffer.pending`` / ``buffer.dropped_by_channel``
            (медленный сток) и ``errors_to_floor`` (ошибка не дошла ни до одного канала);
          - ``provenance`` (Task 5.12) — слой-победитель у КАЖДОГО действующего ключа:
            ``framework`` | ``app`` | ``recipe`` | ``session``, с конкретным файлом-
            источником там, где он известен. Четыре слоя без ответа на «почему у меня
            INFO» превращают отладку в полдня — поэтому это не украшение секции, а
            условие, при котором слои вообще имеет смысл вводить;
          - ``layers`` — что именно держит сессия (L3) прямо сейчас;
          - ``audit`` (Task 5.9) — хвост смен наблюдаемости: *когда* и *чем*
            (командой, правкой файла, подметальщиком, ``switch``), включая
            неудавшиеся. Провенанс отвечает «каким слоём задан ключ», аудит —
            «когда это сделали и что из этого не получилось»; без второго
            вопроса первый не закрывает инцидент.

        Не мутирует состояние: только чтение живых менеджеров и стека слоёв.
        Аудит эта команда, соответственно, не пополняет — читающая команда,
        оставляющая след, сделала бы журнал шумом о самом себе.

        **Оговорка про ``flush`` (сверено ревью Ф5, корзина 2 п.11).** «Не мутирует»
        сказано про КОНФИГУРАЦИЮ и про аудит, и это точно. Но параметр ``flush``
        доступен любому клиенту и дожимает буферы менеджеров — то есть меняет
        ТАЙМИНГИ батчинга наблюдаемой системы, хотя и не её настройки. Поэтому он
        выключен по умолчанию (панель GUI опрашивает эту команду постоянно, и flush
        на каждом опросе менял бы политику батчинга наблюдаемого процесса), а просят
        его только те, кому нужен когерентный снимок счётчиков: ``config.reload`` и
        оба замера ``config_reload_verified``.

        ``audit_limit`` — сколько последних записей вернуть (по умолчанию 20:
        ответ команды не должен раздуваться до всего кольца). ``dropped`` в
        ответе отличает «аудит полон» от «смен не было».
        """
        from ..configs.observability_layers import (
            process_observability_layers,
            recipe_defaults_apply_to,
        )
        from ..managers.observability_reload import (
            observability_counters,
            observability_effective,
            observability_provenance,
        )
        from ..managers.observability_flight import (
            FLIGHT_RECORDER_ATTR,
            flight_plane_report,
        )
        from ..managers.observability_wiring import (
            EVENT_SELECTOR_ATTR,
            document_plane_report,
            event_plane_report,
            forwarders_plane_report,
            observation_plane_report,
            stats_plane_report,
        )

        from ..managers.observability_ttl import ttl_report

        args = self._merge_args(data, kwargs)
        svc = self._services
        logger = getattr(svc, "logger_manager", None)
        error = getattr(svc, "error_manager", None)
        stats = getattr(svc, "stats_manager", None)
        # Ф5, ревью-блокер S2: та же дорога, которой резолвер порта достаёт
        # слот ``observation`` (``observation_port`` ступень 1) — здесь нужен
        # именно МЕНЕДЖЕР (у него есть ``get_stats()``), а не бесхозный вид
        # ступени 2, поэтому напрямую через ``get_manager``, а не через
        # ``observation_port(svc)``.
        observation = _safe_get_manager(svc, "observation")
        layers = process_observability_layers(svc)
        try:
            audit_limit = int(args.get("audit_limit", 20))
        except (TypeError, ValueError):
            audit_limit = 20
        # Task 5.11: оркестраторская добавка (секция брокера подписки). Хук, а не
        # ветка «если это PM»: process_module не обязан знать, кто над ним, — тот
        # же приём, что у `capabilities_extra`. Процесс без хука отдаёт прежний
        # ответ бит-в-бит.
        extra: dict = {}
        extra_fn = getattr(svc, "observability_introspect_extra", None)
        if callable(extra_fn):
            try:
                extra = dict(extra_fn() or {})
            except Exception as exc:  # noqa: BLE001 — читающая команда не падает из-за добавки
                extra = {"extra_error": str(exc)}
        # Ф2.6, шаг 6: разбор конкретного имени по запросу. Секция появляется ТОЛЬКО
        # когда её попросили: панель GUI дёргает эту команду постоянно, и разбор на
        # каждом опросе раздувал бы ответ ради данных, которых никто не читает.
        # Принимается и одно имя, и список — оператор чаще сравнивает два соседних
        # источника, чем смотрит один.
        resolved: dict = {}
        asked = args.get("resolve")
        if asked is not None and callable(getattr(logger, "resolve_rule", None)):
            names = [asked] if isinstance(asked, str) else list(asked)
            for candidate in names:
                resolved[str(candidate)] = logger.resolve_rule(str(candidate))

        return {
            "success": True,
            "process": svc.name,
            "effective": observability_effective(
                logger=logger,
                error=error,
                stats=stats,
                # Ф4 (4.1): отбор широких записей — часть действующего состояния
                # плоскости, а не отдельная витрина. Тот же селектор ниже отдаёт
                # счётчики через `event_plane_report`; здесь — действующие ручки,
                # без которых `config.reload` не может их подтвердить.
                event_selector=getattr(svc, EVENT_SELECTOR_ATTR, None),
                # Ф5 (5.1): ручки дампа — тоже часть действующего состояния
                # плоскости, и без них `config.reload` не может их подтвердить.
                flight_recorder=getattr(svc, FLIGHT_RECORDER_ATTR, None),
                # Фв4 плана «порт наблюдений» (4.1): действующая политика порта
                # читается у ЖИВОГО гейта heartbeat'а — без неё правка
                # ручки порта не может быть подтверждена (`unverifiable`
                # при `checked=0` читалось бы как норма).
                heartbeat=getattr(svc, "_heartbeat", None),
            ),
            **({"resolve": resolved} if resolved else {}),
            # `flush` (Task 5.7) — просьба о КОГЕРЕНТНОМ снимке: дожать буферы,
            # чтобы «записано» включало всё уже эмитированное. По умолчанию
            # выключен: панель GUI опрашивает эту команду постоянно, и flush на
            # каждом опросе менял бы политику батчинга наблюдаемой системы.
            # `hub` (Ф7.2): потери ObservabilityHub считались и наружу не выходили.
            "counters": observability_counters(
                logger=logger,
                error=error,
                stats=stats,
                observation=observation,
                hub=getattr(svc, "_observability_hub", None),
                flush=bool(args.get("flush")),
            ),
            "provenance": observability_provenance(layers, logger=logger),
            # Ф5.2: политика истории — порог записи и пределы ретеншена, плюс
            # сколько строк лежит сейчас. Без readback'а ручка неотличима от
            # сломанной: «вкладка пуста» одинаково выглядит и при высоком пороге,
            # и при неподнятом сторе, и лечится это по-разному.
            **self._history_report(),
            # C3 (major-10): третья плоскость наконец отвечает на «доезжает ли».
            # Прежде секции не было вовсе: `DocumentStore.dropped` рос, и прочитать
            # его снаружи было нечем — при том что докстринг ЭТОЙ ЖЕ команды
            # формулирует «без readback'а ручка неотличима от сломанной».
            **document_plane_report(svc),
            # Этап 6, 1.1: то же самое для плоскости stats. Метрика возврата не
            # имеет (сигнатура дословна StatsManager), поэтому «писать некуда»
            # наблюдаемо ТОЛЬКО отсюда — без этой строки счётчик
            # `without_plane` рос бы в процессе и не читался ничем.
            **stats_plane_report(svc),
            # Ф3 (задача 3.2, шаг 0): секция порта наблюдений — та же тройка
            # `effective`/`provenance`/`counters`, что у логгера. `writers`
            # строится независимо от hub'а (закрывает критерий П4 задачи 3.3
            # целиком), `counters` читают потери канала `kind=observation`.
            **observation_plane_report(svc),
            # Ф4 (4.1): третья точка дороги ручек `observability.events` — и
            # единственное место, где видно, СКОЛЬКО широких записей прорежено.
            # Читается ЖИВОЙ селектор, а не конфиг: пересчёт из того же
            # источника показывал бы согласие всегда, в том числе когда правка
            # до селектора не доехала.
            **event_plane_report(svc),
            # Ф5 (5.1): единственное место, где видно, сколько дампов сделано,
            # сколько записей в них легло, сколько файлов вытеснено ретеншеном
            # и по какому из ТРЁХ разных диагнозов отказано. Читается живой
            # рекордер, а не конфиг: пересчёт из того же источника показывал бы
            # согласие всегда, в том числе когда правка до него не доехала.
            **flight_plane_report(svc),
            # Task 0.5c (c6): счётчики форвардеров хвоста по подписчикам —
            # sent/messages/dropped/send_failed; читается живой реестр процесса.
            **forwarders_plane_report(svc),
            "audit": layers.audit.view(audit_limit),
            **extra,
            "layers": {
                "session_keys": list(layers.session_keys()),
                "app_source": layers.app_source,
                "recipe_source": layers.recipe_source,
                # Task 5.13: действует ли на ЭТОТ процесс оптовый ключ рецепта
                # (`defaults` и короткая форма). У оркестратора — нет, и без
                # этого поля `provenance` показывал бы у него `layer=app` там,
                # где у соседа `layer=recipe`, не объясняя почему. Значение
                # берётся из того же `recipe_defaults_apply_to`, которым правило
                # и исполняется: два источника разошлись бы, и readback начал бы
                # описывать не то, что происходит.
                "recipe_defaults_applied": recipe_defaults_apply_to(svc.name),
                # Task 5.8: сроки правок, действующая политика, идёт ли подметальщик
                # и последние авто-возвраты. Без последнего пункта «а куда делся мой
                # DEBUG» отвечается только чтением файла лога.
                **ttl_report(svc, layers),
            },
        }

    def _history_report(self) -> dict:
        """Секция ``history`` ответа ``introspect.observability`` (Ф5.2).

        Отвечает на вопрос, который вкладка «Логи» задаёт первым: **почему тут
        пусто**. Три разных причины дают одну и ту же пустоту — стор не поднят,
        порог выше пишущих записей, ретеншен уже срезал, — и различить их можно
        только этими полями.

        Стора нет → секция говорит именно это, а не молчит: у процесса без воркеров
        (а значит без hub'а) истории нет ПО ПОСТРОЕНИЮ, и молчание отправило бы
        искать поломку там, где её нет.
        """
        svc = self._services
        store = getattr(svc, "_observability_store", None)
        policy = getattr(svc, "_observability_history_policy", None)
        if store is None:
            return {
                "history": {
                    "enabled": False,
                    "reason": (
                        "у процесса нет стора истории — он заводится вместе с hub'ом, то есть у процесса с воркерами"
                    ),
                }
            }
        report: dict = {"enabled": True, "db_path": getattr(store, "db_path", "")}
        if isinstance(policy, dict):
            report.update(
                {
                    "level": policy.get("level"),
                    "max_rows": policy.get("max_rows"),
                    "max_age_sec": policy.get("max_age_sec"),
                    "purge_interval_sec": policy.get("purge_interval_sec"),
                }
            )
        try:
            # Ф3.2 (находка ревью 2026-08-25): род `observation` добавлен в перечень.
            # Список был буквальной тройкой, и с появлением четвёртого рода секция
            # перестала быть счётом ТАБЛИЦЫ: на стенде она называла 18 824 строки,
            # тогда как в файле лежало 18 938 — двадцать три observation-строки не
            # считал никто. Это не косметика витрины: `purge` режет по `id` БЕЗ
            # разбора рода, бюджет `max_rows` общий на все роды и все процессы, и
            # эта секция — единственное место, откуда оператор видит, кто его съедает.
            report["rows"] = {kind: store.count(kind) for kind in ("log", "error", "stats", "observation")}
        except Exception as exc:  # noqa: BLE001 — читающая команда не падает из-за счёта
            report["rows_error"] = str(exc)
        return {"history": report}

    def _cmd_introspect_queues(self, data=None, **kwargs) -> dict:
        """Глубины собственных очередей процесса (backpressure-диагностика).

        Растущая system/data-очередь = процесс не успевает разгребать вход —
        частая причина «команда/кадр будто не доходит».

        Task 4.5b: ``queue_sizes`` (только глубины) сохранён; рядом ``queues`` —
        ``{тип: {size, maxsize}}`` и ``chain_queue`` — ``{size, maxsize}`` очереди
        DataReceiver -> PipelineExecutor (``None`` — у процесса нет data-плоскости).
        ``maxsize`` — ёмкость: глубина без неё не отличает «3 из 6» от «3 из 5000».
        """
        svc = self._services
        sizes: dict = {}
        detail: dict = {}
        queues = getattr(svc, "queues", None)
        if isinstance(queues, dict):
            for qtype, q in queues.items():
                size = self._queue_size(q)
                sizes[qtype] = size
                detail[qtype] = {"size": size, "maxsize": self._queue_maxsize(q)}
        chain = getattr(svc, "chain_queue", None)
        chain_info = None if chain is None else {"size": self._queue_size(chain), "maxsize": self._queue_maxsize(chain)}
        return {
            "success": True,
            "process": svc.name,
            "queue_sizes": sizes,
            "queues": detail,
            "chain_queue": chain_info,
        }

    @staticmethod
    def _queue_size(q: Any) -> int | None:
        try:
            return q.qsize()
        except (NotImplementedError, OSError, AttributeError):
            return None  # qsize недоступен (macOS) — диагностично само по себе

    @staticmethod
    def _queue_maxsize(q: Any) -> int | None:
        """Ёмкость очереди: число; ``0`` — без предела; ``None`` — узнать нельзя.

        «Без предела» у двух видов очередей выглядит по-разному: ``queue.Queue(0)`` хранит 0,
        ``multiprocessing.Queue(0)`` — ``SEM_VALUE_MAX`` (2147483647). Оба приводятся к 0,
        чтобы ``None`` значил только «неизвестно» (ревью 4.5, находка 5).
        """
        from multiprocessing.synchronize import SEM_VALUE_MAX

        # ponytail: у multiprocessing.Queue ёмкость лежит только в CPython-приватном
        # ``_maxsize`` (публичного аксессора нет) — сломается, если CPython его переименует;
        # тогда вернётся None, а не исключение. У queue.Queue — публичный ``maxsize``.
        m = getattr(q, "maxsize", None)
        if m is None:
            m = getattr(q, "_maxsize", None)
        if not isinstance(m, int):
            return None
        return 0 if m <= 0 or m >= SEM_VALUE_MAX else m

    def _cmd_introspect_memory(self, data=None, **kwargs) -> dict:
        """Инвентарь памяти процесса: SHM / пул займов / очереди (Ф2 Task 2.4).

        Отвечает на «что с памятью процесса» — то, чего нет даже у GUI (GUI видит
        state/логи/телеметрию, но не память/SHM/очереди). **Только статистика**
        (Dict at Boundary) — кадры и содержимое SHM по IPC не гоняем.

        Best-effort: каждая секция независима, недоступная подсистема → ``None``
        (НЕ ошибка). Процесс без shared_resources отвечает ``success=True`` с
        null-секциями. Секции:

        - ``memory`` — ``MemoryManager.get_stats()`` (счётчики created/written/errors,
          processes_with_handles, is_owner). Доступ: ``shared_resources._memory_manager``
          (тот же фасад, что читает ``introspect.router_stats``; пиклится в дочерний
          процесс — не в ``_PICKLE_EXCLUDE``).
        - ``pool`` — подмножество ПУБЛИЧНОГО ``router_manager.get_stats()`` (F6): loan-
          протокол SHM-колец живёт в ``FrameShmMiddleware``, а его счётчики уже
          агрегированы в ``get_stats`` (``frame_loan_pools``/``frame_slots_*``/
          ``frame_loan_exhausted``). Читаем оттуда, НЕ дублируя агрегацию по приватному
          ``_frame_middlewares`` (была третья точка сборки). Секция ``null``, если
          loan-протокол не активен (``frame_loan_pools == 0``).
        - ``queues`` — глубины собственных очередей (как ``introspect.queues``).
        - ``shm_registry`` — инвентарь ``ShmRegistry``. Реестр — launcher-level
          файл-маркер (Windows cleanup), в штатном дочернем процессе он НЕ
          прикреплён к менеджерам → обычно ``None``; per-process число открытых
          SHM-хендлов доступно в секции ``memory`` (``processes_with_handles``).
        - ``os`` — RSS/VMS процесса ОС (``{rss, vms, pid}``) по СВОЕМУ pid через
          ``psutil``. Имя команды обещало «память процесса», но процессной памяти ОС
          в инвентаре SHM/пула/очередей не было. Best-effort: нет ``psutil`` → ``None``.
        """
        svc = self._services
        sr = getattr(svc, "shared_resources", None)

        # --- memory: MemoryManager.get_stats() ---
        memory = None
        mm = getattr(sr, "_memory_manager", None) if sr is not None else None
        if mm is not None and hasattr(mm, "get_stats"):
            try:
                stats = mm.get_stats()
                memory = stats if isinstance(stats, dict) else None
            except Exception:  # noqa: BLE001 — best-effort: секция null, не ошибка
                memory = None

        # --- pool: подмножество ПУБЛИЧНОГО router_manager.get_stats() (F6) ---
        # Не читаем приватный _frame_middlewares (была третья точка агрегации, дубль
        # get_stats). loan-счётчики уже агрегированы в get_stats публично.
        pool = None
        router = getattr(svc, "router_manager", None)
        if router is not None and hasattr(router, "get_stats"):
            try:
                rstats = router.get_stats()
                loan_pools = int(rstats.get("frame_loan_pools", 0) or 0)
                if loan_pools > 0:  # loan-протокол активен
                    pool = {
                        "loan_pools": loan_pools,
                        "slots_released": int(rstats.get("frame_slots_released", 0) or 0),
                        "slots_reclaimed": int(rstats.get("frame_slots_reclaimed", 0) or 0),
                        "loan_exhausted": int(rstats.get("frame_loan_exhausted", 0) or 0),
                    }
            except Exception:  # noqa: BLE001 — best-effort: секция null, не ошибка
                pool = None

        # --- queues: глубины собственных очередей (как introspect.queues) ---
        queues = None
        qs = getattr(svc, "queues", None)
        if isinstance(qs, dict):
            queues = {}
            for qtype, queue in qs.items():
                try:
                    queues[qtype] = queue.qsize()
                except (NotImplementedError, OSError, AttributeError):
                    queues[qtype] = None  # qsize недоступен (macOS) — диагностично

        # --- shm_registry: инвентарь ShmRegistry (обычно null в дочернем процессе) ---
        shm_registry = None
        reg = None
        for owner in (sr, mm):
            if owner is None:
                continue
            reg = getattr(owner, "shm_registry", None) or getattr(owner, "_shm_registry", None)
            if reg is not None:
                break
        if reg is not None and hasattr(reg, "all_names"):
            try:
                names = sorted(str(n) for n in reg.all_names())
                shm_registry = {"names": names, "count": len(names)}
            except Exception:  # noqa: BLE001 — best-effort
                shm_registry = None

        # --- os: RSS/VMS процесса ОС по СВОЕМУ pid ---
        # Имя команды обещает «память процесса», но раньше секции самой процессной
        # памяти ОС тут не было — инвентарь SHM/пула/очередей её не покрывает. RSS/VMS
        # добираем через psutil; best-effort: нет psutil / отказ → секция ``None``.
        os_memory = None
        try:
            import psutil

            proc = psutil.Process()  # свой pid
            mi = proc.memory_info()
            os_memory = {"rss": int(mi.rss), "vms": int(mi.vms), "pid": proc.pid}
        except Exception:  # noqa: BLE001 — best-effort: секция null, не ошибка
            os_memory = None

        return {
            "success": True,
            "process": svc.name,
            "memory": memory,
            "pool": pool,
            "queues": queues,
            "shm_registry": shm_registry,
            "os": os_memory,
        }

    def _cmd_introspect_telemetry(self, data=None, **kwargs) -> dict:
        """Readback телеметрийного gate процесса (Ф4 Task 4.1 плана truth-holes-closure).

        Закрывает дыру «gate виден только по эффекту»: до этой команды единственным
        способом узнать, публикуется ли метрика, было наблюдать её появление/пропажу
        в дереве — то есть догадываться по следствию. Теперь состояние читается прямо.

        **Только чтение** — ни одна плоскость не трогается (в отличие от
        ``telemetry.reconfigure``). Тонкая обёртка над уже существующими
        ``ProcessHeartbeat.current_telemetry_publish()`` / ``current_unknown_metrics()``.

        Секции ответа:

        - ``gate_active`` — есть ли живой publisher-gate. ``False`` → секции
          ``telemetry.publish`` нет/она выключена, и ВСЕ метрики публикуются каждый
          тик (backward-compat, PC 1.2) — тогда ``publish``/``resolved`` пусты, а
          причина названа в ``note`` (не «нет данных», а «нечего резолвить»);
        - ``publish`` — эффективная секция живого gate (``TelemetryPublishConfig.to_dict``):
          ровно то, из чего gate принимает решения;
        - ``resolved`` — развёрнутое ``{metric: {enabled, interval_sec}}`` по ВСЕМ
          каталога :func:`gated_metrics` с уже применённым наследованием ``default_interval_sec``.
          Отвечает на вопрос оператора «а fps сейчас публикуется?» без пересчёта правил
          в голове;
        - ``unknown_metrics`` — ключи ``metrics``, которых нет в каталоге метрик
          (опечатка вида ``latency`` вместо ``latency_ms``);
        - ``gated_metrics`` — каталог известных метрик (справочник против опечаток);
        - ``throttle_rules`` — правила ЦЕНТРАЛЬНОГО store-троттла, если процесс их
          держит (только оркестратор; у остальных ``None``). Вторая плоскость
          (IPC-страховка, ADR-PM-017) тоже перестаёт быть невидимой;
        - ``levels`` (Task 3.2, ADR-PM-035) — **пакетный снимок текущих уровней**:
          один запрос → все метрики и все воркеры сразу (форма пути как у тика:
          ``workers.*`` + ``state.*``, включая ``state.shm.*``). Это то, что собирает
          телеметрийный тик, а НЕ весь ``processes.<name>.state`` дерева: ключи, которые
          пишут ДРУГИЕ публикаторы (``uptime``/``status``/``pid`` от ПМ, прикладные
          фронты от плагинов), сюда не попадают — ADR-PM-035 и граница ADR-PM-038.
          Уровень, ОБЪЯВЛЕННЫЙ плагином (``ctx.declare_metric``), сюда попадает: с
          Task 3.5 его собирает тот же тик. Секции выше отвечают
          «что публикуется», ``levels`` — «сколько СЕЙЧАС», и отвечает **независимо от
          publisher-гейта**: гейт про push, а не про то, что процесс знает о себе.
          Закрытая публикация → ноль трафика в дерево, но снимок по-прежнему есть.
          ``None`` = сенсоров нет (нет ``ProcessHeartbeat`` / воркеров / показаний), а
          не «команда не сработала». Новой команды опроса не заводится — развилка РТ-3
          решена расширением этой (ADR-PM-035);
        - ``telemetry_publish_failed`` (Task 0.9, M-7) — сколько раз публикация телеметрии процесса в
          дерево бросила исключение (``proxy.merge`` / ``proxy.delete`` / публикация health) с старта.
          Недоставку роутера (``StateProxy._send`` глотает её сам, ERROR в его логе) счётчик не видит.
          ``None`` — у процесса нет ``ProcessHeartbeat``;
        - ``snapshot_ts`` — **wall-clock** (эпоха, ``time.time()``) момента сборки
          ЭТОГО ОТВЕТА. Эпоха, а не ``time.monotonic()``: monotonic одного процесса
          несравним с часами потребителя на другой стороне IPC. Тот же выбор и по той
          же причине, что у ``timestamp`` heartbeat-сообщения. Цена: перевод системных
          часов назад делает поле убывающим.

          **Чего это поле НЕ даёт — возраста ЧИСЕЛ.** Оно измеряет возраст ответа, а не
          свежесть уровней: у остановленного воркера два опроса с разницей 4.00 с несут
          разные ``snapshot_ts`` и идентичные ``fps``/``latency_ms`` (``status`` при этом
          ``running``). А если завис процесс целиком, ответа не будет вовсе — то есть в
          самом тяжёлом случае поле не доезжает. Не строить на нём индикатор «живо»:
          признак движения — per-worker ``cycles`` внутри ``levels`` (счётчик
          завершённых циклов: стоит → числа протухли). Судить по ПАРЕ. Отдельно:
          у процесса без heartbeat'а ответ несёт ``levels=None`` и при этом свежий
          ``snapshot_ts`` — штамп есть всегда, показаний может не быть.

        Best-effort по образцу ``introspect.memory``: недоступная подсистема → ``None``
        в своей секции, а не ошибка всей команды.

        **Только чтение, и это проверяется:** опрос не публикует (ноль merge/set в
        дерево) и не двигает расписание гейта (``_next_due`` не продвигается — снимок
        не зовёт ``due_metrics()``).
        """
        import time

        from ..configs.telemetry_publish_config import gated_metrics

        svc = self._services
        heartbeat = getattr(svc, "_heartbeat", None)

        result: dict = {
            "success": True,
            "process": svc.name,
            "gate_active": False,
            "publish": None,
            "resolved": None,
            "unknown_metrics": [],
            "gated_metrics": list(gated_metrics()),
            "throttle_rules": None,
            # Ключ присутствует ВСЕГДА, включая вырожденные случаи: «поля нет» и
            # «показаний нет» — разные ответы, и потребитель (как и приёмочный тест)
            # обязан их различать. Значение подставляется ниже.
            "levels": None,
            # M9 (Ф2, задача 2.3): достижимый тик воркера — тот же
            # `ProcessHeartbeat._telemetry_tick()`, что решает реальную частоту, просто
            # не выставленный наружу раньше. Ключ присутствует ВСЕГДА, тем же приёмом,
            # что `levels` строкой выше: у процесса без heartbeat'а спрашивать нечего.
            "tick_effective_sec": None,
            # Task 0.9 (M-7): число отказов публикации телеметрии в дерево (merge/delete/health) с
            # старта процесса. Ключ ВСЕГДА (у процесса без heartbeat'а — None), тем же приёмом, что `levels`.
            "telemetry_publish_failed": None,
            # Штамп берётся ДО снятия — снимок сделан в этот момент или сразу после,
            # никогда раньше.
            "snapshot_ts": time.time(),
        }

        if heartbeat is None:
            result["note"] = "у процесса нет ProcessHeartbeat — publisher-gate не применяется"
        else:
            # Снимок уровней снимается ПЕРВЫМ и в своём try: он не зависит от gate, и
            # отказ readback'а гейта (ниже, ветка success=False) не должен уносить с
            # собой единственные живые числа ответа.
            result["snapshot_ts"] = time.time()
            # M9: тик — тоже НЕ зависит от gate (`_telemetry_tick()` уже сегодня
            # фолбэчит на `self._interval`, когда gate не собран) — тот же довод, что
            # у `levels` выше: сломанный readback гейта не должен уносить с собой
            # число, которое gate вообще не спрашивает.
            try:
                result["tick_effective_sec"] = heartbeat.current_telemetry_tick()
            except Exception:  # noqa: BLE001 — best-effort секция, не отказ команды
                result["tick_effective_sec"] = None
            result["telemetry_publish_failed"] = getattr(heartbeat, "telemetry_publish_failed", None)
            try:
                result["levels"] = heartbeat.current_levels_snapshot()
            except Exception as exc:  # noqa: BLE001 — best-effort секция, не отказ команды
                result["levels"] = None
                result["levels_error"] = f"current_levels_snapshot: {exc}"

            try:
                publish = heartbeat.current_telemetry_publish()
            except Exception as exc:  # noqa: BLE001 — readback не должен ронять команду
                return {
                    "success": False,
                    "process": svc.name,
                    "reason": f"current_telemetry_publish: {exc}",
                    # Уровни уже сняты и от гейта не зависят — отдаём их даже с отказом
                    # readback'а: иначе сломанный гейт уносил бы с собой единственные
                    # живые числа ответа.
                    "levels": result["levels"],
                    "snapshot_ts": result["snapshot_ts"],
                }
            if publish is None:
                # Формулировка — ФАКТ, а не вывод (ред. 2026-08-18). Здесь стояло
                # «нет секции telemetry.publish»: на живом стенде секция БЫЛА в боевом
                # system.yaml, но лежала по адресу config.telemetry, которого сломанный
                # читатель не видел. Ответ уверенно назвал причину — и увёл диагностику
                # в конфиг, где всё было в порядке. Команда видит отсутствие ГЕЙТА и
                # только о нём вправе говорить; почему его нет — скажет лог сборки.
                result["note"] = (
                    "gate не собран — все метрики публикуются каждый тик; "
                    "почему именно (секция не задана / не найдена по адресу / не разобралась / "
                    "снята рантайм-командой) — в логе процесса, строка '[telemetry] publisher-gate'. "
                    "Строки нет вовсе → heartbeat не стартовал (heartbeat_interval <= 0), "
                    "искать 'Heartbeat отключён'"
                )
            else:
                result["gate_active"] = True
                result["publish"] = publish
                # Блокер Б1 ревью Ф4: вердикт обязан быть про ТОТ путь, решение
                # по которому эта секция и принимает. Считает ЖИВОЙ гейт (то же
                # `decide`, что и выдаёт разрешение на тике); readback без гейта
                # сюда не попадает — ветка под `publish is None` выше.
                live = getattr(heartbeat, "current_resolved_metrics", None)
                resolved = live() if callable(live) else None
                result["resolved"] = resolved if resolved is not None else self._resolve_gated_metrics(publish)
                result["resolved_plane"] = self._resolved_plane()
                try:
                    result["unknown_metrics"] = heartbeat.current_unknown_metrics()
                except Exception:  # noqa: BLE001 — best-effort секция
                    result["unknown_metrics"] = []

        # Вторая плоскость: central-троттл (живёт только у оркестратора).
        throttle = self._resolve_store_throttle()
        rules = getattr(throttle, "rules", None) if throttle is not None else None
        if isinstance(rules, dict):
            result["throttle_rules"] = dict(rules)
        return result

    @staticmethod
    def _resolved_plane() -> dict:
        """Про КАКИЕ пути говорит ``resolved`` — и про какие НЕ говорит.

        Блокер Б1 ревью Ф4: два readback'а одной живой системы противоречили
        друг другу об ОДНОМ листе. ``resolved`` называл ``frame_count``
        выключенным (решение легаси-секции по ИМЕНИ), а плагинный лист
        ``processes.<P>.state.plugins.capture.frame_count`` продолжал шагать —
        решение по нему принимает политика порта по ПУТИ. Вердикт без адреса
        читается как вердикт про всё, поэтому адрес называется вслух, а имя
        поддерева берётся из константы, а не переписывается сюда руками.
        """
        from ..configs.observation_policy import PORT_SUBTREE_PATTERN

        return {
            "paths": "processes.<процесс>.state.<имя>",
            "decided_by": "telemetry.publish (+ observability.observation, если правило адресует этот путь)",
            "not_covered": PORT_SUBTREE_PATTERN,
            "not_covered_decided_by": "observability.observation",
            "see": "introspect.observability → observation.provenance.sources (решение ПО ПУТИ, с источником)",
        }

    @staticmethod
    def _resolve_gated_metrics(publish: dict) -> dict:
        """Развернуть эффективную секцию в ``{metric: {enabled, interval_sec}}``.

        Наследование ``default_interval_sec`` считает сам конфиг (``resolve``) — здесь
        только обход каталога :func:`gated_metrics`, чтобы читатель видел итог, а не правила.
        """
        from ..configs.telemetry_publish_config import TelemetryPublishConfig, gated_metrics

        config = TelemetryPublishConfig.from_dict(publish)
        out: dict = {}
        for metric in gated_metrics():
            enabled, interval = config.resolve(metric)
            out[metric] = {"enabled": bool(enabled), "interval_sec": float(interval)}
        return out

    # ========================================================================
    # OBSERVABILITY CONTROL PLANE — config.reload / logger.sink.* (Ф1 Task 1.4)
    # Реализация ADR-CRM-006 п.3 поверх ГОТОВЫХ reconfigure/sink-реестра.
    # ========================================================================

    def _register_observability_commands(self) -> None:
        """Зарегистрировать config.reload / logger.sink.enable / logger.sink.disable.

        IPC-двойник hot-reload watcher'а (тот живёт в оркестраторе, эти команды
        адресуются ЛЮБОМУ процессу). Оба пути идут через один
        ``apply_observability_layers`` → ``reconfigure`` — не конфликтуют.
        """
        cm = self._services.command_manager
        if not cm:
            return

        specs = [
            (
                "config.reload",
                self._cmd_config_reload,
                "Применить секции observability и/или telemetry (логи, sink'и, publisher-gate, троттл) на лету",
            ),
            (
                "telemetry.reconfigure",
                self._cmd_telemetry_reconfigure,
                "Рантайм-переконфигурация телеметрии: publisher-gate (publish) и/или троттл (throttle)",
            ),
            # Task 5.10.e: каноническое имя называет ОХВАТ. Команда адресует три
            # плоскости параметром `manager` с Ф0.6, а имя всё это время
            # называло одну — оператор искал ручку для ошибок под `error.*` и не
            # находил. Старые имена оставлены живыми алиасами (ниже): они
            # записаны в сохранённых сессиях драйвера и в MCP-инструментах, и
            # ломать их ради красоты имени было бы ценой не по покупке.
            (
                "observability.sink.enable",
                self._cmd_logger_sink_enable,
                "Включить приёмник по имени на плоскости manager=logger|error|stats (register_channel)",
            ),
            (
                "observability.sink.disable",
                self._cmd_logger_sink_disable,
                "Выключить приёмник по имени на плоскости manager=logger|error|stats (unregister_channel)",
            ),
            (
                "observability.sink.tail",
                self._cmd_logger_sink_tail,
                "Прочитать последние N записей приёмника, хранящего их у себя (type=memory)",
            ),
            (
                "logger.sink.enable",
                self._cmd_logger_sink_enable,
                "Алиас observability.sink.enable (имя до 5.10; охват тот же — три плоскости)",
            ),
            (
                "logger.sink.disable",
                self._cmd_logger_sink_disable,
                "Алиас observability.sink.disable (имя до 5.10; охват тот же — три плоскости)",
            ),
            (
                "logger.sink.tail",
                self._cmd_logger_sink_tail,
                "Алиас observability.sink.tail (имя до 5.10)",
            ),
            (
                "log.tail.subscribe",
                self._cmd_log_tail_subscribe,
                "Подписать адрес на LogRecord'ы процесса с level ≥ порога (router-push)",
            ),
            (
                "log.tail.unsubscribe",
                self._cmd_log_tail_unsubscribe,
                "Снять подписку на tail логов процесса",
            ),
            (
                "observability.persist",
                self._cmd_observability_persist,
                "Сохранить рантайм-правки наблюдаемости в спутник рецепта (слой L2)",
            ),
            (
                "observability.tail.subscribe",
                self._cmd_observability_tail_subscribe,
                "Подписать GUI-адрес на live-хвост наблюдаемости (log/stats/error → observability.record)",
            ),
            (
                "observability.tail.unsubscribe",
                self._cmd_observability_tail_unsubscribe,
                "Снять подписку на live-хвост наблюдаемости процесса",
            ),
        ]
        for name, handler, desc in specs:
            cm.register_command(name, self._typed(name, handler), metadata={"description": desc}, tags=["system"])
        self._services._log_debug(
            "Встроенные команды config.reload / telemetry.reconfigure / logger.sink.* / log.tail.* зарегистрированы",
            module="lifecycle",
        )

    def _cmd_config_reload(self, data=None, **kwargs) -> dict:
        """Перечитать/применить секции observability И/ИЛИ telemetry (Ф1 Task 1.4 + PC 3.1).

        Task 5.12 — **у секции observability теперь есть слой-адресат**, и он разный
        у двух намерений, которые исторически носила одна команда:

          * **inline** ``data["observability"]`` = «примени вот это сейчас» — ручка
            оператора, пишет в **L3 (сессия)**. Поэтому она переживает последующий
            ``config.reload`` из файла: файл владеет L1, не L3. ``data["persist"]``
            зарезервирован под запись в рецепт (задача 5.12.f) и **пока НЕ реализован:
            команда на него отказывает**. Молча принятый флаг был ловушкой — оператор
            уходил уверенным, что записал правку навсегда, а она лежала в L3 со сроком
            и исчезала сама. Постоянную запись делает ``observability.persist``;
          * **файл** = «перечитай источники» — заменяет **L1**, оставляя L2 (дельта
            рецепта) и L3 (сессию) на месте, и пересобирает конфиг из слоёв.

        ``data["observability_reset"]`` — список ключей (``"log_level"``,
        ``"channels.messages_file.enabled"``), которые надо УДАЛИТЬ из L3. Удалить,
        а не присвоить прежнее значение: присвоение порвало бы связь с нижним слоем
        навсегда — поменяется дефолт, а сессия продолжит держать старое число.

        Источник секций (по приоритету):
          1. inline: ``data["observability"]`` и/или ``data["telemetry"]`` (dict);
          2. файл конфига по ``data["path"]`` / ``get_config("observability_config_path")``
             (тот же путь, что читает hot-reload watcher) — читаются ОБЕ секции.

        Применение делегируется в единые идемпотентные пути:
        ``apply_observability_layers`` (Logger/Error/Stats, пересборка из слоёв) и (PC 3.1)
        ``apply_telemetry_reconfigure`` (publisher-gate процесса + центральный троттл
        оркестратора). Один ``config.reload`` может нести ОБЕ секции — применяются обе,
        не конфликтуя (тот же приём достаёт менеджеры/heartbeat/store из контекста svc).

        Backward-compat: нет ни одной секции (и нет файла) → ошибка, как раньше; нет
        telemetry в сообщении → telemetry-плоскость НЕ трогается.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services

        # `persist` зарезервирован докстрингом и НЕ реализован. Пока это так —
        # отказ, а не молчаливое игнорирование (корзина 2 п.10 ревью Ф5).
        # Принятый и выброшенный флаг — ложный сигнал: оператор уходит уверенным,
        # что записал правку в рецепт, а она лежит в L3 со сроком и исчезает сама.
        # Постоянная запись существует, её делает `observability.persist`, и отказ
        # обязан назвать её — иначе он сообщает о проблеме, но не о выходе.
        # Проверка стоит ДО любой записи в слой: «отказано, но всё-таки записано»
        # было бы вторым костылём поверх первого.
        if args.get("persist"):
            return {
                "success": False,
                "reason": (
                    "persist в config.reload не реализован (ключ зарезервирован): правка легла бы "
                    "в слой сессии со сроком и исчезла. Постоянную запись делает команда "
                    "observability.persist — она пишет спутник рецепта"
                ),
            }

        obs_section = args.get("observability")
        telemetry_section = args.get("telemetry")  # PC 3.1 (inline)
        source = "inline"
        obs_reset = args.get("observability_reset") or []
        # switch рецепта = новая сессия: L3 обязан обнулиться У ВСЕХ разом. Иначе
        # выжившие (protected) процессы сохранят ручки, пересозданные — потеряют,
        # и система окажется в лоскутном состоянии, где introspect соседей врёт
        # по-разному. Отдельный флаг, а не «сбросить перечисленное»: инициатор
        # switch не знает и не обязан знать, что именно держит каждый процесс.
        obs_clear = bool(args.get("observability_session_clear"))
        # R6: switch несёт не только «забудь ручки», но и НОВЫЙ слой рецепта.
        # Живьём (2026-07-29) без этого переживший switch protected-процесс
        # продолжал крутить секцию ПРЕЖНЕГО рецепта, а пересозданный сосед —
        # секцию текущего: соседи расходились в ответе на «что говорит активный
        # рецепт». `None` = «switch про слой L2 молчит» (обычный reload), `{}` =
        # «новый рецепт молчит про наблюдаемость» — и это разные вещи.
        obs_recipe = args.get("observability_recipe")
        obs_recipe_path = args.get("observability_recipe_path")
        obs_recipe_given = isinstance(obs_recipe, dict) or bool(obs_recipe_path)
        # R4 (Task 5.11.f): «перечитай слой L2 со СВОЕГО адреса» — зеркало файловой
        # ветки для L1. Watcher за спутником живёт только у оркестратора (детям
        # своих watcher'ов не заводим — один наблюдатель на файл), и до 5.11 правка
        # спутника доезжала только до менеджеров оркестратора: дети узнавали о ней
        # лишь на следующем рестарте. Тело слоя собирает ТА ЖЕ функция, что и boot.
        obs_recipe_refresh = bool(args.get("observability_recipe_reload"))
        # Сброс — тоже повод пересобрать: без этого «удали ключ» ничего бы не изменило
        # до следующего reload, то есть команда молча откладывала бы свой эффект.
        obs_requested = (
            isinstance(obs_section, dict) or bool(obs_reset) or obs_clear or obs_recipe_given or obs_recipe_refresh
        )
        # Замечание 2 ревью 5.10: режим проверяется ЗДЕСЬ, до любой записи в слой.
        # Прежде его судил только `_apply_telemetry_section`, а ветка observability
        # вливала publish в слой раньше неё — и `telemetry_mode="bogus"` вместе с
        # секцией observability проходил как успех. Task 1.2 finding-1 воскресала
        # на одном пути из трёх, то есть отказ зависел от соседней секции.
        telemetry_mode = str(args.get("telemetry_mode", "replace"))
        if isinstance(telemetry_section, dict):
            from ..managers.telemetry_reload import VALID_MODES

            if telemetry_mode not in VALID_MODES:
                return {
                    "success": False,
                    "process": svc.name,
                    "mode": telemetry_mode,
                    "reason": f"неизвестный режим {telemetry_mode!r}; допустимы {'|'.join(VALID_MODES)}",
                }
            # Замечание 1 ревью 5.10, второй путь: срок без единого адресата в
            # слоях (нет observability-секции и нет publish) молча пропадал бы.
            if args.get("ttl") is not None and not obs_requested and "publish" not in telemetry_section:
                return {
                    "success": False,
                    "process": svc.name,
                    "reason": (
                        "ttl нечему адресовать: нет ни inline-секции observability, ни telemetry.publish; "
                        "throttle — центральная политика оркестратора, срока у неё нет"
                    ),
                }
        # Task 5.8: срок жизни inline-правки. Проверяем до применения — команда с
        # опечаткой в ttl не имеет права применить секцию и «заодно» отказать.
        ttl, ttl_error = _parse_ttl(args)
        if ttl_error is not None:
            return {"success": False, "process": svc.name, "reason": ttl_error}

        # Файловый фолбэк — только если НИ ОДНОЙ секции нет inline (прежнее поведение +
        # telemetry из того же файла).
        if not obs_requested and not isinstance(telemetry_section, dict):
            from ..configs.observability_layers import read_process_config

            # Замечание 2 ревью 5.8: файл владеет L1 — бессрочным слоем, и срок к
            # нему неприменим. Прежняя редакция принимала ttl и молча его теряла:
            # оператор уходил с уверенностью, что правка временная, а она вечная.
            # Отказ ДО чтения файла — ничего не применено.
            if ttl is not None:
                return {
                    "success": False,
                    "process": svc.name,
                    "reason": (
                        "ttl применим только к inline-секции observability (слой сессии); "
                        "reload из файла заменяет слой приложения, у которого срока нет"
                    ),
                }
            path = args.get("path") or read_process_config(svc, "observability_config_path")
            if not path:
                return {"success": False, "reason": "нет секции observability/telemetry и пути к конфигу"}
            try:
                from ...data_schema_module.serialization.converter import DataConverter

                loaded = DataConverter.load_from_file(path)
            except Exception as exc:  # noqa: BLE001 — вернуть причину инициатору
                return {"success": False, "reason": f"не удалось прочитать конфиг {path}: {exc}"}
            obs_section = (loaded.get("observability", {}) if isinstance(loaded, dict) else {}) or {}
            telemetry_section = loaded.get("telemetry") if isinstance(loaded, dict) else None
            source = str(path)

            # Task 2.2 (находка C): config.reload из ФАЙЛА несёт только GLOBAL publish —
            # boot же мержил global + per-process override рецепта. Восстанавливаем overlay
            # из сохранённой ассемблером сырой дельты (telemetry_override), иначе reload
            # молча терял бы per-process настройку метрик (boot ≠ reload).
            if isinstance(telemetry_section, dict):
                # Живая находка 5.12: на ДЕТЯХ конфиг едет целым proc_dict, и плоское
                # чтение возвращало None — то есть починка находки C (задача 2.2)
                # работала только на оркестраторе. Читаем тем же устойчивым способом.
                from ..configs.observability_layers import read_process_config as _read_cfg

                override = _read_cfg(svc, "telemetry_override")
                if override:
                    from ...data_schema_module import deep_merge

                    telemetry_section = dict(telemetry_section)
                    telemetry_section["publish"] = deep_merge(telemetry_section.get("publish") or {}, override)

        # Task 2.1 (находка Н-4): содержимое телеметрии судится ЗДЕСЬ — после того,
        # как секция окончательно собрана (inline либо прочитана из файла вместе с
        # per-process overlay), и ДО первой записи в слой. Место выбрано не по вкусу:
        # ветка observability ниже кладёт СВОЮ секцию в L3 раньше, чем доходит до
        # телеметрии, — проверь мы телеметрию там, отказ приходил бы уже поверх
        # изменённого состояния. Ровно тот же довод, по которому здесь же, выше,
        # стоят проверки `telemetry_mode` и `ttl`.
        if telemetry_section is not None:
            from ..configs.observability_layers import LAYER_APP as _LAYER_APP
            from ..configs.observability_layers import validate_telemetry_section

            try:
                validate_telemetry_section(
                    telemetry_section,
                    layer="session" if source == "inline" else _LAYER_APP,
                )
            except ValueError as exc:
                return {
                    "success": False,
                    "process": svc.name,
                    "source": source,
                    "reason": str(exc),
                }

        # Task 3.1: под-секция, у которой на ЭТОМ процессе нет исполнителя. Ответ
        # РАЗНЫЙ по месту — та же политика, что у неизвестных ссылок (Task 5.5 /
        # ADR-PM-031) и по той же причине:
        #   * inline — ручка оператора, адрес написан руками → отказ ДО любой
        #     записи в слой. Прежде такая правка отвечала `success=true` при
        #     `applied.throttle=false`, занимала слот L3 с дефолтным сроком и не
        #     действовала никогда;
        #   * файл → голос в ответе, а не отказ: секция `telemetry.throttle`
        #     совершенно законна в общем `system.yaml` (её адресат — оркестратор),
        #     а читают этот файл ВСЕ, и отказ здесь валил бы reload у каждого
        #     ребёнка из-за строчки, адресованной не ему.
        #     РЕЦЕПТ и switch сюда НЕ входят — они въезжают в слой мимо этой
        #     двери и голоса не получают (ADR-PM-034, «Известный долг»). Первая
        #     редакция комментария перечисляла их здесь, и это было неправдой.
        # Место — здесь, рядом с `validate_telemetry_section`, и по тому же
        # доводу: секция уже окончательно собрана (inline либо файл + overlay), а
        # ветка observability ниже кладёт СВОЮ секцию в L3 раньше телеметрии.
        # Проверь мы её там — отказ приходил бы поверх изменённого состояния, и
        # существовал бы лишь на одной из ДВУХ дорог этой двери (вторая —
        # `config.reload` c секцией observability, вливающая телеметрию в слой
        # вызовом `_merge_telemetry_layer` мимо `_apply_telemetry_section`).
        # Номер строки здесь не пишется намеренно: прежний указатель «:1820»
        # протух молча, пока комментарий вокруг него переписывали.
        telemetry_no_receiver: list[str] = []
        if isinstance(telemetry_section, dict):
            from ..managers.observability_reload import (
                format_telemetry_unaddressable,
                telemetry_unaddressable,
            )

            telemetry_no_receiver = telemetry_unaddressable(svc, telemetry_section)
            if telemetry_no_receiver and source == "inline":
                return {
                    "success": False,
                    "process": svc.name,
                    "source": source,
                    "reason": format_telemetry_unaddressable(svc, telemetry_no_receiver),
                    "telemetry_no_receiver": telemetry_no_receiver,
                }

        result: dict = {"success": True, "process": svc.name, "source": source}
        if telemetry_no_receiver:
            # Файловая половина правила: применить остальное и сказать ВСЛУХ.
            # Поле в ответе — образец `unknown_refs` рядом.
            #
            # Голос живёт ТОЛЬКО здесь, у ответа. Первая редакция комментария
            # обещала, что долговечный след кладёт аудит слоёв и покрывает дороги
            # без ответа (watcher) — ревью воспроизвело обратное: запись
            # `rebuild` на `observability_reload.py:747` не несёт `applied`, и
            # факта «получателя не было» в аудите нет ни на одной из тех дорог.
            # Долг назван в ADR-PM-034 («Известный долг»); обещание снято, чтобы
            # искать след не шли туда, где его нет.
            result["telemetry_no_receiver"] = telemetry_no_receiver
            _log_no_recv = getattr(svc, "_log_error", None)
            if callable(_log_no_recv):
                _log_no_recv(
                    format_telemetry_unaddressable(svc, telemetry_no_receiver),
                    module="lifecycle",
                )
        # Секцию телеметрии в слой вливает РОВНО ОДНА из двух веток ниже. Флаг, а
        # не «нет ли поля в ответе»: пустой результат применения — законный
        # (получателей нет), и по его отсутствию вторая ветка влила бы ту же
        # секцию повторно.
        telemetry_layered = False

        # --- observability (если задана inline, сброшена или прочитана из файла) ---
        if obs_requested or (source != "inline" and isinstance(obs_section, dict)):
            from ..configs.observability_layers import LAYER_APP, process_observability_layers
            from ..managers.observability_reload import (
                apply_observability_layers,
                observability_counters,
                observability_effective,
                telemetry_targets,
            )
            from ..managers.observability_flight import FLIGHT_RECORDER_ATTR
            from ..managers.observability_wiring import (
                EVENT_SELECTOR_ATTR,
                reapply_observability_store_level,
                resolve_history_policy,
            )

            layers = process_observability_layers(svc)
            _logger = getattr(svc, "logger_manager", None)
            _error = getattr(svc, "error_manager", None)
            _stats = getattr(svc, "stats_manager", None)
            # Ф2 (задача 2.2, критерий 3): третья точка дороги `commands.log_success` —
            # без неё правка легла бы в слой и не действовала бы (см. `_rebuild_and_apply`).
            _command = getattr(svc, "command_manager", None)
            # Ф5, ревью-блокер S2 — тот же геттер, что и в introspect.observability.
            _observation = _safe_get_manager(svc, "observation")

            # Task 5.5: ссылки, за которыми нет приёмника. Ответ РАЗНЫЙ по месту, и
            # это не вкус:
            #   * inline — ручка оператора, имя написано руками → отказ ДО любой
            #     записи в слой, состояние не изменилось. Узнать об опечатке через
            #     час по отсутствию логов дороже, чем сейчас;
            #   * файл/рецепт/switch → применить остальное и сказать ВСЛУХ. Отказ
            #     здесь означал бы, что опечатка в спутнике валит switch рецепта.
            # Известные имена считаются ДО применения: после него опечатка уже в
            # конфиге, и «известное» включало бы её саму.
            #
            # ФР-2: и расчёт сирот, и громкая строка теперь живут в
            # `observability_refs` — здесь остаётся только выбор политики. Прежде
            # они были написаны ЗДЕСЬ, и потому существовали лишь на этой дороге:
            # соседние ветки того же обработчика (конверт switch'а, перечитка
            # спутника) клали тело в слой молча.
            from ..configs.observability_refs import (
                format_unknown_refs,
                merge_unknown_refs,
                report_unknown_refs,
                unknown_refs_for,
            )

            # B2 (major-8): ЗНАЧЕНИЯ судятся до любой записи в слой — по той же
            # политике «inline отказывает», что и у неизвестных ссылок ниже.
            # `replace_layer`/`session_set` держат ту же проверку у себя, но по
            # этой дороге секция въезжает в L3 напрямую (`layer_merge`), и без
            # проверки здесь мусор попал бы в сессию мимо обоих.
            from ..configs.observability_layers import (
                format_unknown_keys,
                unknown_section_keys,
                validate_layer_section,
            )

            try:
                validate_layer_section(obs_section, layer="session" if source == "inline" else LAYER_APP)
            except ValueError as exc:
                return {
                    "success": False,
                    "process": svc.name,
                    "source": source,
                    "reason": str(exc),
                }

            if source == "inline":
                _unknown_refs = unknown_refs_for(svc, obs_section)
                if _unknown_refs:
                    return {
                        "success": False,
                        "process": svc.name,
                        "reason": format_unknown_refs(_unknown_refs),
                        "unknown_refs": _unknown_refs,
                    }
            else:
                _unknown_refs = report_unknown_refs(svc, obs_section, source=source)
                if _unknown_refs:
                    result["unknown_refs"] = _unknown_refs
                # Задача 5.4, файловая половина правила. Отказа здесь нет (см.
                # `validate_layer_section`), поэтому голос: ответ инициатору + та
                # же громкая строка, что у ссылок без приёмника рядом. Долговечный
                # след кладёт `replace_layer` в аудит — он покрывает и дороги без
                # ответа (watcher `system.yaml`, watcher спутника).
                _stray_keys = unknown_section_keys(obs_section)
                if _stray_keys:
                    result["unknown_keys"] = _stray_keys
                    _log_stray = getattr(svc, "_log_error", None)
                    if callable(_log_stray):
                        _log_stray(
                            format_unknown_keys(_stray_keys, layer=LAYER_APP, source=source),
                            module="lifecycle",
                        )

            # Блокер ревью 5.8: правка слоя и её применение — ОДИН критический
            # блок. Прежняя редакция считала `deep_merge(layers.session, ...)` и
            # присваивала результат вне лока; подметальщик, попавший в этот зазор,
            # получал результат, где просроченный ключ ВОСКРЕС — и уже без срока
            # (его `session_touch` не касался). Журнал при этом объявлял возврат,
            # то есть врал, а снятый приёмник оставался снятым навсегда. RLock
            # реентерабелен, и `apply_observability_layers` берёт его же изнутри.
            with layers.lock:
                if source == "inline":
                    # Ручка оператора пишет в СЕССИЮ (L3), не в L1: иначе следующий
                    # файловый reload молча стирал бы её — ровно та живая находка,
                    # ради которой заведена эта задача.
                    if isinstance(obs_section, dict):
                        from ..configs.observability_layers import flatten_section, layer_merge

                        # Секция мержится целиком, минуя `session_set`: запись в
                        # аудит за неё кладёт `session_touch` ниже — он и есть
                        # место, где ключи этой правки перечисляются поимённо.
                        # Мерж — `layer_merge` (правило Г3): присланная дельта новее
                        # того, что уже в сессии, и её `{}` — владение. С каноном
                        # оператор не мог СНЯТЬ то, что сам же поставил минуту назад:
                        # `{"scopes": {}}` молча наследовал прошлую правку.
                        held = set(flatten_section(layers.session).keys())
                        layers.session = layer_merge(layers.session, obs_section)
                        # Владение пустотой РОНЯЕТ листья сессии — путь, которого при
                        # каноническом мерже не существовало (тот только добавлял), и
                        # потому сроки за ним не убирались. Найдено гейтом корзины 2.1:
                        # снятый ключ уносил своё значение, но оставлял свой дедлайн, и
                        # readback обещал оператору возврат правки, которой больше нет.
                        # Приём тот же, что на пути `telemetry replace` выше: снять
                        # сроки и назвать снятое В ТОЙ ЖЕ записи аудита.
                        shadowed = sorted(held - set(flatten_section(layers.session).keys()))
                        if shadowed:
                            layers.session_forget_expiry(shadowed)
                        # Task 5.8: срок ставится КЛЮЧАМ ЭТОЙ правки, а не всей сессии —
                        # иначе одна команда продлевала бы жизнь чужим, давно забытым
                        # ручкам, и «включил DEBUG и забыл» вернулось бы через заднюю дверь.
                        touched = layers.session_touch(
                            flatten_section(obs_section).keys(),
                            ttl,
                            origin=_ORIGIN_RELOAD,
                            removed=shadowed or None,
                        )
                        result["ttl_sec"] = touched
                else:
                    # Файл — источник L1. L2 (дельта рецепта) и L3 (сессия) остаются:
                    # файл про них ничего не знает и не имеет права их отменять.
                    layers.replace_layer(LAYER_APP, obs_section, source=source, origin=_ORIGIN_RELOAD)

                # R6: новый слой L2 въезжает ДО сброса сессии — порядок «слои
                # снизу вверх». Пересборка ниже одна на оба изменения: два
                # применения подряд дали бы промежуточный конфиг, которого ни
                # один слой не описывает.
                if obs_recipe_given:
                    from ..configs.observability_layers import (
                        LAYER_RECIPE,
                        OVERRIDE_CONFIG_KEY,
                        RECIPE_PATH_CONFIG_KEY,
                        resolve_recipe_section,
                    )

                    # Содержимое слоя меняет ТОЛЬКО присланная секция. Адрес без
                    # секции — это «рецепт переехал», а не «рецепт опустел»:
                    # `resolve_recipe_section(None, …)` вернул бы `{}`, и одинокий
                    # ретаргет молча стирал бы настройки конвейера (ревью R6,
                    # находка 1: `config.reload` с одним путём уводил WARNING→INFO).
                    body = (
                        resolve_recipe_section(obs_recipe, svc.name) if isinstance(obs_recipe, dict) else layers.recipe
                    )
                    # Адрес рецепта — отдельный факт от содержимого слоя:
                    # `recipe_source` после первого `persist` указывает на
                    # СПУТНИК, а `observability.persist` спрашивает, где лежит
                    # РЕЦЕПТ. Живьём (R6) без этой строки «сохранить» после
                    # switch писало спутник рецепта, с которого ушли.
                    update_config = getattr(svc, "update_config", None)
                    if obs_recipe_path and callable(update_config):
                        update_config(RECIPE_PATH_CONFIG_KEY, str(obs_recipe_path))
                        result["recipe_path"] = str(obs_recipe_path)
                    # Находка 1 ревью 5.11: вместе с адресом обязана переехать и
                    # БАЗА слоя. `OVERRIDE_CONFIG_KEY` — долька L2 этого процесса,
                    # и её читает `compose_recipe_layer`, когда слой пересобирают
                    # с диска (R4). Оставь мы здесь дольку ПОКИНУТОГО рецепта —
                    # первая же правка спутника нового воскресила бы ключи
                    # старого: воспроизведено на пережившем switch процессе
                    # (`log_level: WARNING` рецепта A всплыл при активном B,
                    # который про наблюдаемость молчит). Инвариант простой:
                    # ключ описывает ДЕЙСТВУЮЩУЮ дольку рецепта, всегда.
                    # Спутник сюда не пишется намеренно — иначе снятый из него
                    # ключ въехал бы в базу и не исчез бы уже никогда.
                    #
                    # ФР-3: до неё утверждение было верным только здесь. Спутник
                    # въезжал в базу РАНЬШЕ, у отправителя: PM домерживал его в
                    # конверт switch'а, а прототип — в секцию рецепта на boot и
                    # на пересборке. То есть `body` ниже уже нёс спутника, и
                    # комментарий описывал инвариант, нарушенный на главной
                    # прод-дороге. Теперь конверт везёт только рецепт, и спутник
                    # кладётся ровно строкой ниже — поверх базы, а не в неё.
                    if callable(update_config):
                        update_config(OVERRIDE_CONFIG_KEY, dict(body) if isinstance(body, dict) else {})

                    # Резидуал 5.11-R2: слой собирается ТОЙ ЖЕ функцией, что на
                    # boot — из дельты рецепта И спутника. Прежде switch клал
                    # только дельту, и спутник НОВОГО рецепта переживший процесс
                    # видел лишь после рестарта: два процесса одного конвейера
                    # читали одну пару файлов по-разному, а разойтись им нельзя
                    # («boot ≡ reload»). Адрес и база записаны выше — именно их
                    # `compose_recipe_layer` и читает, поэтому порядок обязателен.
                    from ..configs.observability_companion import compose_recipe_layer as _compose

                    try:
                        # ФР-2: третьим значением едут сироты — их посчитала и
                        # назвала вслух сама `compose_recipe_layer`. До ФР-2 эта
                        # дорога клала тело в слой молча, и опечатка, записанная
                        # в спутник командой `observability.persist`, доезжала до
                        # менеджеров как законный ключ.
                        body, composed_source, _recipe_refs = _compose(svc)
                    except Exception as exc:  # noqa: BLE001 — битый спутник не роняет switch
                        composed_source = str(obs_recipe_path or "")
                        log_error = getattr(svc, "_log_error", None)
                        if callable(log_error):
                            log_error(
                                f"[observability] спутник нового рецепта не прочитан ({obs_recipe_path}): {exc} "
                                "— слой собран без него",
                                module="lifecycle",
                            )
                        # Спутник не прочитан — но в слой всё равно едет долька
                        # рецепта, и её ссылки проверены быть обязаны: иначе
                        # «битый спутник» становился бы способом внести опечатку
                        # молча.
                        _recipe_refs = report_unknown_refs(svc, body, source=composed_source)
                    if _recipe_refs:
                        result["unknown_refs"] = merge_unknown_refs(result.get("unknown_refs") or {}, _recipe_refs)
                    result["recipe_layer"] = list(
                        layers.replace_layer(
                            LAYER_RECIPE,
                            body,
                            source=composed_source or str(obs_recipe_path or "") or None,
                            origin=_ORIGIN_SWITCH,
                        )
                    )

                # R4: перечитка слоя L2 с диска. Идёт ПОСЛЕ ветки switch'а и до
                # сброса сессии — тот же порядок «слои снизу вверх», и та же одна
                # пересборка внизу. Слой ЗАМЕНЯЕТСЯ целиком: домержи мы его к
                # текущему, снятый из спутника ключ не исчез бы уже никогда.
                if obs_recipe_refresh:
                    from ..configs.observability_companion import compose_recipe_layer
                    from ..configs.observability_layers import LAYER_RECIPE as _LAYER_RECIPE

                    try:
                        # ФР-2: сироты считает та же `compose_recipe_layer` —
                        # перечитка спутника ничем не отличается от boot'а, и
                        # трактовать одну пару файлов двумя способами нельзя.
                        body, source, _refresh_refs = compose_recipe_layer(svc)
                    except Exception as exc:  # noqa: BLE001 — битый спутник не роняет reload
                        return {
                            "success": False,
                            "process": svc.name,
                            "reason": f"слой рецепта не перечитан: {exc}",
                        }
                    if _refresh_refs:
                        result["unknown_refs"] = merge_unknown_refs(result.get("unknown_refs") or {}, _refresh_refs)
                    result["recipe_layer"] = list(
                        layers.replace_layer(
                            _LAYER_RECIPE,
                            body,
                            source=source or None,
                            origin="reload:companion",
                        )
                    )

                if obs_clear:
                    dropped = list(layers.session_clear(origin=_ORIGIN_SWITCH))
                    unknown = []
                else:
                    dropped, unknown = [], []
                    for key in obs_reset:
                        # Сброс ветки снимает ВСЕ листья под ней — перечисляем именно
                        # их, а не запрошенный путь: замечание 3 ревью 5.8, где отчёт
                        # называл `scopes`, а исчезал ещё и сосед под ним.
                        removed = layers.session_reset_keys(str(key), origin=_ORIGIN_RELOAD)
                        (dropped.extend(removed) if removed else unknown.append(str(key)))

                # 1.5m-fix (п.6): слой L2 сменился (switch или перечитка спутника) — назвать, что из
                # `documents` слоёв выше L1 приёмник отвергнет при следующей сборке. Правило имени
                # слоя и голос — те же, что у сборки приёмника; сам приёмник здесь не пересобирается.
                if obs_recipe_given or obs_recipe_refresh:
                    from ..managers.observability_wiring import documents_layer_refusals

                    _docs, _overlay, documents_rejected, overlay_dropped = documents_layer_refusals(svc, layers)
                    if documents_rejected:
                        result["documents_rejected"] = documents_rejected
                    if overlay_dropped is not None:
                        result["documents_overlay_dropped"] = overlay_dropped

                # Task 5.10.f/g: секция телеметрии въезжает в ТОТ ЖЕ слой, что и
                # всё остальное, — иначе файл продолжал бы стирать ручку
                # оператора. Само применение сделает пересборка ниже.
                if isinstance(telemetry_section, dict):
                    result["telemetry_ttl_sec"] = self._merge_telemetry_layer(
                        layers,
                        telemetry_section,
                        source=source,
                        mode=telemetry_mode,
                        ttl=ttl,
                        origin=_ORIGIN_RELOAD,
                    )
                    telemetry_layered = True

                try:
                    expanded = apply_observability_layers(
                        layers,
                        logger=_logger,
                        error=_error,
                        stats=_stats,
                        log_info=getattr(svc, "_log_info", None),
                        **telemetry_targets(svc),
                        # Ф4 (4.1): живой селектор широких записей — получатель
                        # ручек `observability.events`. Без него правка легла бы
                        # в слой и не подействовала: селектор создаётся один раз
                        # на старте, и пересборка обязана донести до него ручки.
                        event_selector=getattr(svc, EVENT_SELECTOR_ATTR, None),
                        # Ф5 (5.1): живой рекордер дампов — получатель ручек
                        # `observability.flight`. Без него правка легла бы в слой
                        # и не подействовала: рекордер создаётся один раз на
                        # старте, и пересборка обязана донести до него ручки.
                        flight_recorder=getattr(svc, FLIGHT_RECORDER_ATTR, None),
                        # Ф2 (2.2): живой CommandManager — получатель ручки
                        # `observability.commands.log_success` (см. докстринг
                        # `_rebuild_and_apply`).
                        command=_command,
                        origin=_ORIGIN_SWITCH if obs_clear else _ORIGIN_RELOAD,
                    )
                except Exception as exc:  # noqa: BLE001
                    return {"success": False, "reason": f"reconfigure failed: {exc}"}
                if expanded.get("telemetry") is not None:
                    result["telemetry_applied"] = expanded["telemetry"]
                if expanded.get("events") is not None:
                    result["events_applied"] = expanded["events"]
                if expanded.get("flight") is not None:
                    result["flight_applied"] = expanded["flight"]
                # Ф1.4 (M17): ТОТ ЖЕ блокер Б2, что тремя строками ниже у
                # `observation_applied`, — применённая политика окон голоса
                # считалась пересборкой и выбрасывалась, за пределами тестов её
                # не читал никто. Форма — дословно соседние `events_applied` /
                # `flight_applied`: третьего способа спросить одно и то же у
                # оператора заводиться не должно.
                if expanded.get("voices") is not None:
                    result["voices_applied"] = expanded["voices"]
                # Блокер Б2 ревью Ф4: отчёт «нет молчаливых потолков» считался
                # `apply_observation_policy` и выбрасывался — за пределами тестов
                # его не читал никто, а единственный сторож смотрел во внутренний
                # словарь `expanded`, то есть доказывал харнесс. Форма — дословно
                # соседние `events_applied`/`flight_applied`, чтобы у оператора не
                # завелось третьего способа спросить одно и то же.
                if expanded.get("observation") is not None:
                    result["observation_applied"] = expanded["observation"]
                # Ф2 (задача 2.3, M9): та же форма, теперь для скаляра. `is not None`,
                # а не «истинно»: `0.0` — легальное применённое значение (гейт heartbeat
                # выключен), и это не то же самое, что «применять было некому».
                if expanded.get("heartbeat_interval_sec") is not None:
                    result["heartbeat_interval_applied"] = expanded["heartbeat_interval_sec"]
                # Ф2 (задача 2.2): `history.level`/`max_rows`/`max_age_sec`/
                # `purge_interval_sec` жили в `svc._observability_history_policy`,
                # выставленном РОВНО ОДИН РАЗ на подъёме (`_wire_observability_hub`) —
                # такт уборки (`sweep_observability_history`) читает именно этот
                # кэш, а не слои заново. Без обновления здесь readback показывал
                # бы применённое значение (см. `history=` в `observability_effective`
                # ниже), а такт уборки продолжал бы жить прежним — расхождение
                # ровно того класса, который вся фаза и лечит. `db_path`/`enabled`
                # сюда НЕ входят: они читаются РОВНО на подъёме стора и решают,
                # поднимать ли его вовсе — «стор появился/исчез на лету» эта
                # задача не берёт (см. ADR-PM-047, остаток).
                store = getattr(svc, "_observability_store", None)
                if store is not None:
                    new_history_policy = resolve_history_policy(svc)
                    old_history_policy = getattr(svc, "_observability_history_policy", None) or {}
                    # Добор ADR-PM-047: до этой правки ЗДЕСЬ обновлялся ТОЛЬКО
                    # кэш, который читает такт уборки (max_rows/max_age_sec/
                    # purge_interval_sec) — `level` подтверждался readback'ом
                    # (см. `history=` ниже) НЕ действуя: живой SQLite-тап
                    # (`StoreTapChannel`, `min_level` задан РОВНО ОДИН РАЗ на
                    # `wire_observability_store` в `_wire_observability_hub`)
                    # продолжал принимать записи по СТАРОМУ порогу — ложный
                    # `confirmed`, худший класс вердикта. Порог переустанавливаем
                    # ТОЛЬКО когда он реально сменился — `reapply_observability_
                    # store_level` создаёт новые `StoreTapChannel` на каждый
                    # вызов, и звать её на каждый `config.reload` (в том числе
                    # тот, что не тронул `history` вовсе) было бы лишней работой
                    # без наблюдаемого эффекта.
                    if new_history_policy.get("level") != old_history_policy.get("level"):
                        svc._observability_store_taps = reapply_observability_store_level(
                            store,
                            _error,
                            _logger,
                            getattr(svc, "name", ""),
                            new_history_policy["level"],
                            # Task 3.3: НОВЫЕ tap'ы создаются здесь же, и без
                            # ёмкости из той же политики они молча вернулись бы
                            # к дефолту — ручка `queue_capacity` действовала бы
                            # только до первого `config.reload`.
                            new_history_policy["queue_capacity"],
                        )
                    svc._observability_history_policy = new_history_policy
                result["applied"] = {"log_level": expanded["logger"].get("default_level")}
                # Что держится сессией — в ответе всегда: слой, о котором не сказано,
                # через час выглядит как необъяснимое поведение процесса.
                result["session_keys"] = list(layers.session_keys())
            if dropped:
                result["reset"] = dropped
            if unknown:
                # Молчаливый no-op на сбросе несуществующего ключа = оператор
                # уверен, что вернул как было, а не вернул ничего.
                result["reset_not_held"] = unknown
            # Readback: фактическое состояние менеджеров ПОСЛЕ применения — инициатор
            # видит эффект (пороги скоупов, каталог, активные каналы), а не эхо входа.
            result["effective"] = observability_effective(
                logger=_logger,
                error=_error,
                stats=_stats,
                event_selector=getattr(svc, EVENT_SELECTOR_ATTR, None),
                flight_recorder=getattr(svc, FLIGHT_RECORDER_ATTR, None),
                # Фв4 (4.1): без этой строки вердикт по секции порта был бы
                # `unverifiable` при `checked=0` — «никто не смотрел» вместо проверки.
                heartbeat=getattr(svc, "_heartbeat", None),
                # Ф2 (задача 2.2, критерий 3): без этих трёх без исключения правка
                # `commands.log_success`/`session_ttl_sec`/`history.*` отвечала бы
                # `unverifiable` — путь запроса некому было сравнить с readback'ом.
                command=_command,
                session_ttl_sec=layers.effective_session_ttl(),
                history=resolve_history_policy(svc),
            )
            # Task 5.7: судить, а не только показывать. Readback лежал в ответе, но
            # `success` означал «применение не упало» — запрошенный ключ, перебитый
            # вышестоящим слоем, и ОПЕЧАТКА в имени давали тот же успех.
            #
            # `success` и `verified` намеренно РАЗНЫЕ поля: «команда сломалась» и
            # «команда ничего не изменила» — разные диагнозы, и слипнись они,
            # различие исчезло бы вместе с возможностью его увидеть.
            if isinstance(obs_section, dict):
                from ..managers.observability_reload import observability_verified

                result["verified"] = observability_verified(obs_section, result["effective"])
            # Task 5.7, вторая половина: БАЗА ОТСЧЁТА для «идут ли записи после
            # смены». Судить о потоке команда не может — поток это разница во
            # времени, а команда исполняется мгновенно; поэтому она отдаёт снимок
            # счётчиков, а вердикт `delivering` выносит тот, кто делает второй
            # замер (`BackendDriver.config_reload_verified`).
            #
            # Место снимка — ПОСЛЕ применения, и это обязательно: окно должно
            # начинаться в момент смены. Возьми базу вызывающий сам до команды —
            # в окно попали бы записи, сделанные ДО новой раскладки, то есть
            # прежний уровень доказывал бы новый. Плюс лишний round-trip за
            # данными, которые всё равно едут этим ответом.
            #
            # Форма — та же, что у `introspect.observability` (ключ `counters`),
            # намеренно: второй снимок читается той же функцией, и разойтись
            # формам двух снимков нечем.
            #
            # `flush=True` здесь НЕ опция: без него в окно наследуются записи
            # самой этой команды (эмитированы до снимка, посчитаны после него —
            # батчинг), и на молчащем процессе поток выглядел бы ненулевым.
            # Замер цены одного опроса — в docstring `observability_counters`.
            result["counters"] = observability_counters(
                logger=_logger, error=_error, stats=_stats, observation=_observation, flush=True
            )
            # Task 5.8: сроки — в ответе КАЖДОГО reload, включая файловый. Файл L3 не
            # трогает, но именно после reload оператор и спрашивает «что у меня ещё
            # висит»; молчание здесь читалось бы как «ничего не висит».
            from ..managers.observability_ttl import ttl_report

            result["session_ttl"] = ttl_report(svc, layers)

        # --- telemetry БЕЗ секции observability: слой ТОТ ЖЕ, но полная
        # пересборка менеджеров логов не нужна — она закрывает и заново
        # открывает файловые приёмники, а телеметрийные правки приходят пачками.
        if isinstance(telemetry_section, dict) and not telemetry_layered:
            try:
                applied, ttl_sec = self._apply_telemetry_section(
                    telemetry_section,
                    source=source,
                    mode=telemetry_mode,
                    ttl=ttl,
                    # Замечание 1 ревью 5.9: обработчик зовут ДВОЕ, и зашитый
                    # здесь `telemetry.reconfigure` подписывал бы `config.reload`
                    # именем команды, которую никто не вызывал.
                    origin=_ORIGIN_RELOAD,
                )
            except Exception as exc:  # noqa: BLE001
                return {"success": False, "reason": f"telemetry reconfigure failed: {exc}"}
            if "error" in applied:
                return {
                    "success": False,
                    "process": svc.name,
                    "source": source,
                    "mode": telemetry_mode,
                    "reason": applied["error"],
                }
            result["telemetry_ttl_sec"] = ttl_sec
            result["telemetry_applied"] = applied

        # Задача 5.7 (вторая половина блокера Н2-4): у телеметрийной правки не было
        # НИ вердикта, ни голоса об опечатке в имени метрики — оба существовали, но
        # только на соседней двери (`telemetry.reconfigure`). Дефект, живущий на
        # одной дороге из двух, воскресает на второй: приёмка спросила `config.reload`
        # и получила `verified=None` и пустоту про метрики.
        if isinstance(telemetry_section, dict):
            heartbeat = getattr(svc, "_heartbeat", None)
            unknown_metrics = getattr(heartbeat, "current_unknown_metrics", None)
            if callable(unknown_metrics):
                # Имя метрики — НЕ опечатка по построению ПРИ default_enabled=True
                # (конфиг сужает набор, а не объявляет белый список) — поэтому здесь
                # голос, а не отказ. При default_enabled=False (ADR-PM-039) секция
                # САМА становится белым списком, и цена той же опечатки меняет
                # класс (находка ревью Д3, 2026-08-18): было fail-open (метрика с
                # опечаткой просто не находит правила и публикуется дефолтом,
                # остальные явные правила работают как задумано), стало fail-closed
                # (единственная запись, что должна была включить метрику, ни на что
                # не сослалась — метрика молчит НАВСЕГДА). Поведение не меняется
                # (голос остаётся голосом, не отказом) — при default_enabled=False
                # этот голос единственный след метрики, которая должна была
                # появиться и не появилась. Поле только при непустом наборе — как у
                # соседней двери.
                names = unknown_metrics() or []
                if names:
                    result["unknown_metrics"] = list(names)
            if "verified" not in result:
                # Честный третий исход вместо тишины: readback плоскости телеметрии
                # `observability_effective` не отдаёт, значит подтверждать нечем — и
                # это ОТВЕТ. Форма та же, что у соседней секции (`unverifiable`
                # несёт запрошенные пути), чтобы потребитель читал одним способом.
                from ..configs.observability_layers import TELEMETRY_KEY as _TELEMETRY_KEY
                from ..configs.observability_layers import flatten_section

                requested = sorted(flatten_section({_TELEMETRY_KEY: telemetry_section}).keys())
                result["verified"] = {
                    "verdict": "unverifiable",
                    "checked": 0,
                    "mismatches": [],
                    "unknown_keys": [],
                    "unverifiable": requested,
                }

        return result

    def _merge_telemetry_layer(
        self,
        layers: Any,
        section: dict,
        *,
        source: str,
        mode: str,
        ttl: float | None,
        origin: str,
    ) -> float | None:
        """Влить секцию ``telemetry`` в СВОЙ слой (Task 5.10.f/g). Возвращает срок.

        Адресат слоя — тот же, что у наблюдаемости, и по той же причине:
        inline — ручка оператора (L3, со сроком), файл — источник L1 (бессрочный,
        сроку неподвластный). До 5.10 обе формы применялись к получателям
        напрямую, и файл затирал ручку молча.

        ``replace`` заменяет ТОЛЬКО названные под-секции. Заменять всё поддерево
        было бы враньём соседней плоскости: оператор, поправивший ``publish``,
        не просил снять свою же дельту троттла.

        **Содержимое сюда приезжает УЖЕ проверенным (Task 2.1).** Своей проверки
        у метода нет намеренно: он пишет ``layers.session`` прямым присваиванием,
        и на дороге ``config.reload`` его зовут ПОСЛЕ того, как секция
        ``observability`` легла в тот же слой, — отказ отсюда приходил бы поверх
        изменённого состояния. Поэтому :func:`validate_telemetry_section` стоит у
        обеих дверей (``config.reload`` и ``telemetry.reconfigure``), до первой
        записи. Ветка ``source != "inline"`` получает вторую проверку от
        ``replace_layer`` — это не запасной предохранитель, а следствие того, что
        ``replace_layer`` обязан судить ЛЮБОЕ тело, чьё бы оно ни было.
        """
        from ...data_schema_module import deep_merge
        from ..configs.observability_layers import LAYER_APP, TELEMETRY_KEY, flatten_section, layer_merge

        if source != "inline":
            # Шов седьмой (найден независимым ревью корзины 2.1). Здесь СВЕЖИЙ файл
            # ложится на действующий слой L1 — то же отношение «новее поверх
            # старше», что и между этажами, значит и правило Г3 то же. С каноном
            # `publish: {}` из файла не владел, и одно и то же значение вело себя
            # по-разному в зависимости от двери: через `config.reload` inline —
            # владело, через файл — нет. Накопления при этом нет только когда рядом
            # приехала секция `observability` (её `replace_layer` идёт выше); файл
            # с одной лишь секцией `telemetry` шёл сюда поверх прежнего L1.
            layers.replace_layer(
                LAYER_APP,
                layer_merge(layers.app or {}, {TELEMETRY_KEY: section}),
                source=source,
                origin=origin,
            )
            return None

        incoming = list(flatten_section({TELEMETRY_KEY: section}).keys())
        removed: list[str] = []
        current = layers.session.get(TELEMETRY_KEY)
        current = dict(current) if isinstance(current, dict) else {}
        if mode == "merge":
            merged = deep_merge(current, section)
        else:
            # Замечание 3(а) ревью 5.10: `replace` ОБЯЗАН заменить, а не лечь
            # поверх. Прежняя редакция звала тот же `deep_merge`, и прошлая
            # правка выживала: `replace` с одним `fps` оставлял в гейте
            # `latency` от предыдущей команды. Режим назывался «замена», а делал
            # слияние. Сроки снятых листьев тоже снимаются — иначе они пережили
            # бы свои ключи и всплыли в readback'е как срок несуществующей правки.
            merged = dict(current)
            for sub, value in section.items():
                stale = current.get(sub)
                if stale:
                    gone = flatten_section({f"{TELEMETRY_KEY}.{sub}": stale}).keys()
                    layers.session_forget_expiry(gone)
                    # Замечание 2 ревью 5.9, воспроизведено: снятые `replace`-ом
                    # листья исчезали из действующей наблюдаемости БЕЗ следа —
                    # ручка оператора пропадала, а аудит показывал только новые
                    # ключи. Перечисляем их в ТОЙ ЖЕ записи: снятие и постановка
                    # здесь один факт, и разносить их по двум записям значило бы
                    # заставить читателя сшивать их по времени.
                    removed.extend(k for k in gone if k not in incoming)
                merged[sub] = value
        replaced = dict(layers.session)
        replaced[TELEMETRY_KEY] = merged
        layers.session = replaced
        # Замечание 3(б) ревью 5.10: срок ставится ключам ЭТОЙ правки, а не всему
        # поддереву. Прежняя редакция брала ключи слитого результата, и `merge`
        # продлевал жизнь чужим, давно забытым ручкам: правка `fps` с ttl=600
        # растягивала до 600с срок `latency`, которому оставалось 2 секунды.
        # «Включил и забыл» возвращалось через заднюю дверь внутри одной секции.
        left = layers.session_touch(incoming, ttl, origin=origin, removed=sorted(set(removed)))
        return left

    def _resolve_store_throttle(self) -> Any:
        """Достать живой ``ThrottleMiddleware`` через StateStoreManager процесса-адресата.

        StateStoreManager держит ТОЛЬКО процесс-оркестратор (``GenericProcessManagerApp``
        — атрибут ``_state_store_manager``, PC 0.1). У обычных процессов его нет → None →
        троттл-плоскость молча пропускается (её единственный адресат — оркестратор).
        Тот же приём, что ``config.reload`` достаёт ``logger_manager`` из ``svc``.

        Делегирует в общий ``resolve_store_throttle`` (PC 3.3, тот же резолв использует
        fan-out ``telemetry.broadcast`` PM) — единая точка, без дубля.
        """
        from ..managers.telemetry_reload import resolve_store_throttle

        return resolve_store_throttle(self._services)

    def _cmd_telemetry_reconfigure(self, data=None, **kwargs) -> dict:
        """Рантайм-переконфигурация телеметрии процесса-адресата (PC 3.1).

        Принимает в ``data`` под-секции (обе опциональны, но хотя бы одна обязательна):
          - ``publish``  → publisher-gate процесса (``ProcessHeartbeat.reconfigure_telemetry``):
            dict → пересобрать gate; ``None`` → выключить gate (все метрики каждый тик);
          - ``throttle`` → центральный store-троттл оркестратора (``ThrottleMiddleware``).

        Применение делегируется в ``apply_telemetry_reconfigure`` — ЕДИНЫЙ путь с
        расширенным ``config.reload`` (``data["telemetry"]``) и файловым watcher'ом.
        ``ProcessHeartbeat`` и ``StateStoreManager`` достаются из контекста процесса тем
        же приёмом, что менеджеры в ``config.reload`` (``getattr(svc, "_heartbeat")`` /
        ``_state_store_manager`` — оба атрибута живут на объекте процесса).

        Task 1.1 — режим применения ``data["telemetry_mode"]`` (``"replace"`` по
        умолчанию | ``"merge"``): ключ-сосед ``publish``/``throttle`` в ``data`` (НЕ внутри
        секции — секция остаётся чистым config-dict для сборки gate/правил). ``merge`` —
        дельта поверх живого состояния (точечная правка не стирает соседние правила/метрики).

        Точка приёма на ребёнке: сообщение ``telemetry.reconfigure`` прилетает от PM
        (Task 1.4 — и адресный per-process путь, и fan-out ``telemetry.broadcast`` теперь
        транзитом через PM, чтобы он детектил ``capped_by_throttle`` central-троттлом), а
        также из расширенного ``config.reload``. Применение адресное — один процесс-адресат.

        Task 2.3: если ``publish`` применён и в эффективной секции остались ключи
        ``metrics``, отсутствующие в каталоге метрик (опечатка в имени метрики), ответ
        дополняется ``"unknown_metrics": [...]`` (отсортированный список). Секция при
        этом не отвергается — поле только для наблюдаемости; пустой набор → поля нет.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services

        # Собираем секцию по НАЛИЧИЮ ключа (publish=None — валидная команда «выключить
        # gate», поэтому проверяем присутствие ключа, а не истинность значения).
        section: dict = {}
        if "publish" in args:
            section["publish"] = args["publish"]
        if "throttle" in args:
            section["throttle"] = args["throttle"]
        if not section:
            return {"success": False, "reason": "нужна хотя бы одна под-секция: publish и/или throttle"}

        mode = str(args.get("telemetry_mode", "replace"))
        # Task 5.10.f: срок проверяем ДО правки — как у остальных ручек (5.8).
        ttl, ttl_error = _parse_ttl(args)
        if ttl_error is not None:
            return {"success": False, "process": svc.name, "reason": ttl_error}
        # Task 2.1 (находка Н-4): содержимое — тоже ДО правки. Вторая дверь в ту же
        # плоскость: `config.reload` судит свою секцию у себя, эта команда — свою
        # здесь. Общее у них правило (`validate_telemetry_section`), а не место:
        # разделяет их то, что до задачи 2.1 отказ приходил ОТ ПОЛУЧАТЕЛЯ, то есть
        # уже поверх записанного слоя.
        from ..configs.observability_layers import LAYER_SESSION, validate_telemetry_section

        try:
            validate_telemetry_section(section, layer=LAYER_SESSION)
        except ValueError as exc:
            return {"success": False, "process": svc.name, "reason": str(exc)}
        # Task 3.1: адресат под-секции — тоже ДО правки, по той же причине, что и
        # содержимое выше. Эта дверь ВСЕГДА inline (ручка оператора), поэтому
        # половина правила здесь одна — отказ; голос существует только на файловой
        # дороге соседней двери (`config.reload`, см. там же).
        #
        # Отказ ЦЕЛИКОМ, даже когда вторая под-секция применима: `publish` уехал
        # бы получателю, а `throttle` — нет, и одна команда оставила бы
        # полу-применённое состояние, про которое ответ говорит «отказ». Ровно от
        # этого inline-половина ADR-PM-031 и защищает: «состояние не изменилось»
        # обязано быть правдой целиком, иначе откатывать нечего и непонятно что.
        from ..managers.observability_reload import (
            format_telemetry_unaddressable,
            telemetry_unaddressable,
        )

        no_receiver = telemetry_unaddressable(svc, section)
        if no_receiver:
            return {
                "success": False,
                "process": svc.name,
                "reason": format_telemetry_unaddressable(svc, no_receiver),
                "telemetry_no_receiver": no_receiver,
            }
        try:
            applied, ttl_sec = self._apply_telemetry_section(
                section, source="inline", mode=mode, ttl=ttl, origin=_ORIGIN_TELEMETRY
            )
        except Exception as exc:  # noqa: BLE001 — вернуть причину инициатору
            return {"success": False, "reason": f"telemetry reconfigure failed: {exc}"}
        if "error" in applied:
            # Task 1.2 finding-1: неизвестный mode → НИЧЕГО не применено. Ошибка не
            # должна хорониться в applied при success=True.
            return {"success": False, "process": svc.name, "mode": mode, "reason": applied["error"]}

        # Task 5.10.g: обе под-секции живут в слое, и обе под сроком. Разницу
        # (у троттла срок ОДИН на всю дельту, а не свой у каждого правила)
        # называем полем, а не умолчанием: оператор, ожидавший per-rule срок,
        # обнаружил бы разницу по пропавшей настройке, то есть позже всего.
        result: dict = {"success": True, "process": svc.name, "applied": applied}
        result["ttl_sec"] = ttl_sec
        result["survives_reload"] = True
        if "throttle" in section:
            result["throttle_ttl_scope"] = "вся дельта целиком (паттерны содержат точки — per-rule срока нет)"
        # Task 2.3: publisher-gate перестроен → отдать инициатору неизвестные ключи
        # metrics (опечатка), если они есть — видимая диагностика вместо тихого no-op.
        # Поле присутствует ТОЛЬКО при непустом наборе (пустой набор — как раньше).
        if applied.get("publish"):
            heartbeat = getattr(svc, "_heartbeat", None)
            unknown = heartbeat.current_unknown_metrics() if heartbeat is not None else []
            if unknown:
                result["unknown_metrics"] = unknown
        return result

    def _cmd_logger_sink_enable(self, data=None, **kwargs) -> dict:
        """Включить sink по имени (ADR-CRM-006 п.3: register_channel).

        Параметр ``manager``: ``logger`` (дефолт) | ``error`` | ``stats``.
        """
        return self._toggle_logger_sink(data, kwargs, enabled=True)

    def _cmd_logger_sink_disable(self, data=None, **kwargs) -> dict:
        """Выключить sink по имени (ADR-CRM-006 п.3: unregister_channel).

        Параметр ``manager``: ``logger`` (дефолт) | ``error`` | ``stats``.
        """
        return self._toggle_logger_sink(data, kwargs, enabled=False)

    def _toggle_logger_sink(self, data, kwargs, *, enabled: bool) -> dict:
        """Общий обработчик logger.sink.enable|disable — делегирует в set_sink_enabled.

        Ф0.6: адресуем каждый из ТРЁХ братьев отдельно, по параметру ``manager``.
        Дефолт ``logger`` — команда существовала до параметра, и старые вызовы
        обязаны продолжать бить туда же.

        Task 5.4: ``sink`` принимает **узор** (``module_*``, ``errors_?ile``) — он
        раскрывается по каталогу адресованной плоскости, и каждое пойманное имя
        получает свой ответ, свой ключ L3 и свой срок. Ось приёмников — единственная,
        где узор нечем заменить: имена каналов плоские, иерархии longest-prefix (Ф2.2)
        и ярлыков-групп (Ф2.5) у них нет по построению.

        Цель ищется по WHITELIST'у, а не через ``hasattr(set_sink_enabled)``.
        Причина конкретная: после подъёма метода в ``ChannelRoutingManager``
        его унаследовал и ``RouterManager``, который наблюдаемостью не является
        вовсе — это транспорт. Generic-резолв «любой менеджер с методом» сделал
        бы message-канал IPC снимаемым одной командой, то есть дал бы способ
        тихо отрезать процессу связь.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        name = str(args.get("sink") or args.get("name") or "").strip()
        if not name:
            return {"success": False, "reason": "sink (имя канала) обязателен"}

        plane = str(args.get("manager") or "logger").strip().lower()
        attr = _SINK_ADDRESSABLE_MANAGERS.get(plane)
        if attr is None:
            allowed = "|".join(sorted(_SINK_ADDRESSABLE_MANAGERS))
            return {
                "success": False,
                "reason": f"manager={plane!r} не адресуем командой sink-control; допустимы {allowed}",
                "process": svc.name,
            }

        # Task 5.8: срок проверяем ДО правки приёмника. Иначе опечатка в ttl
        # оставила бы канал уже снятым, а команду — неуспешной: состояние
        # изменено, ответ говорит «нет». Валидация на входе, а не на выходе.
        ttl, ttl_error = _parse_ttl(args)
        if ttl_error is not None:
            return {"success": False, "reason": ttl_error, "process": svc.name}

        target = getattr(svc, attr, None)
        if target is None or not hasattr(target, "set_sink_enabled"):
            return {"success": False, "reason": f"{attr} недоступен", "process": svc.name}

        # Task 5.4: узор — отдельная ветка, и вход в неё решается ОДНИМ вопросом
        # «есть ли метасимвол». Точное имя не платит за существование узоров ни
        # одной новой строкой на своём пути.
        if any(ch in name for ch in _SINK_GLOB_METACHARS):
            return self._toggle_sinks_by_pattern(
                target,
                plane,
                name,
                enabled=enabled,
                ttl=ttl,
                requested_ttl="ttl" in args,
            )
        return self._toggle_one_sink(
            target,
            plane,
            name,
            enabled=enabled,
            ttl=ttl,
            requested_ttl="ttl" in args,
        )

    def _toggle_sinks_by_pattern(
        self,
        target: Any,
        plane: str,
        pattern: str,
        *,
        enabled: bool,
        ttl: float | None,
        requested_ttl: bool,
    ) -> dict:
        """Раскрыть узор по каталогу СВОЕЙ плоскости и применить к каждому имени (Task 5.4).

        Раскрытие живёт здесь, а не в драйвере, потому что каталог приёмников знает
        только процесс: раскрытие снаружи стоило бы лишнего round-trip'а и жило бы в
        гонке с реестром, который правит эта же команда. Побочная выгода — ручку
        получает любой клиент команды, а не только драйвер.

        Примитив — :func:`fnmatch.fnmatchcase`, а не glob-ходок ``state_store_module``:
        имя приёмника **односегментное** (``module_camera``, ``errors_file``), точек в
        нём нет, и посегментный обход дерева здесь описывал бы несуществующую
        структуру. Регистр значим (``fnmatchcase``) — имена каналов регистрозависимы
        всюду в этой плоскости, и «умное» игнорирование регистра поймало бы соседа.

        **Каждое пойманное имя — своя запись L3 и свой срок.** Общий ключ на узор
        означал бы, что возврат одного приёмника воскрешает остальных, а ``persist``
        закреплял бы в рецепте узор, а не приёмники, которые он поймал в тот раз.

        ``success`` означает то же, что и у точного имени: **что-то изменилось**.
        Узор, поймавший только те приёмники, что уже в требуемом состоянии, — не
        успех и не сбой, а названный no-op (``unchanged``); узор, не поймавший
        ничего, — отказ с перечнем каталога. Тихого «ок, ничего не сделано» здесь
        нет: класс, закрытый 5.5, не имеет права воскреснуть через узор.
        """
        import fnmatch

        svc = self._services
        catalog = _sink_catalog(target)
        matched = [n for n in catalog if fnmatch.fnmatchcase(n, pattern)]
        base = {
            "pattern": pattern,
            "manager": plane,
            "process": svc.name,
            "matched": matched,
        }
        if not matched:
            return {
                "success": False,
                "reason": (
                    f"узор {pattern!r} не поймал ни одного приёмника плоскости {plane!r}; каталог: {catalog or '—'}"
                ),
                "catalog": catalog,
                **base,
            }
        results = {
            name: self._toggle_one_sink(
                target,
                plane,
                name,
                enabled=enabled,
                ttl=ttl,
                requested_ttl=requested_ttl,
            )
            for name in matched
        }
        changed = [name for name, res in results.items() if res.get("success")]
        unchanged = [name for name in matched if name not in changed]
        out = {
            "success": bool(changed),
            "changed": changed,
            "unchanged": unchanged,
            "results": results,
            **base,
        }
        if not changed:
            out["reason"] = (
                f"узор {pattern!r} поймал {len(matched)} приёмник(ов), "
                f"и все уже в требуемом состоянии (enabled={enabled})"
            )
        return out

    def _toggle_one_sink(
        self,
        target: Any,
        plane: str,
        name: str,
        *,
        enabled: bool,
        ttl: float | None,
        requested_ttl: bool,
    ) -> dict:
        """Одно имя приёмника: правка, запись в L3 и ответ про срок.

        Выделено из :meth:`_toggle_logger_sink` задачей 5.4 — узору нужно ровно это
        тело, применённое к каждому пойманному имени. Поведение точного имени не
        меняется ни в одном поле.
        """
        svc = self._services
        # Затронутые маршруты собираются ДО операции: после disable канала уже
        # нет, и «что я сейчас погасил» стало бы неотвечаемым вопросом.
        routes = []
        resolve_routes = getattr(target, "routes_using_sink", None)
        if callable(resolve_routes):
            routes = list(resolve_routes(name))
        ok = target.set_sink_enabled(name, enabled)
        # Task 5.12: удачная правка записывается в слой L3, и только поэтому она
        # переживает `config.reload`. До этого она жила рантайм-множеством, которое
        # пересборка не видела: `sink.disable` → `config.reload` → канал снова
        # активен, молча (воспроизведено на живом прогоне).
        session_key = self._record_sink_in_session(plane, name, enabled, ttl) if ok else None
        # `enabled` = ДОСТИГНУТОЕ состояние, а не запрошенное (живая находка
        # 2026-07-28). Прежняя редакция эхом возвращала аргумент, и отказ выглядел
        # как `{"success": false, "enabled": true}` — оператор, читающий соседнее
        # поле, оставался в уверенности, что канал вернулся. Провал enable
        # означает «канала так и нет», провал disable — «его и не было»: в обоих
        # случаях достигнутое состояние ложно.
        result = {
            "success": bool(ok),
            "sink": name,
            "enabled": bool(enabled and ok),
            # Приёмка 2.8: назвать затронутое. Снятие приёмника вслепую
            # обнаруживается по отсутствию логов, то есть позже всего.
            "routes": routes,
            "manager": plane,
            "process": svc.name,
            # Ключ слоя L3, которым правка закреплена, либо None. None означает
            # «переживёт до первого reload и не дальше» — и это ОТВЕТ, а не
            # умолчание: молчащее различие между двумя плоскостями оператор
            # обнаружил бы только по пропавшей настройке.
            "session_key": session_key,
            "survives_reload": session_key is not None,
        }
        # Task 5.8: срок — только там, где есть чему жить.
        if session_key is not None:
            result.update(self._session_ttl_answer(session_key))
        else:
            # Отказ «канал уже в этом состоянии» ничего не записывает. Task 5.10.d
            # снимает отсюда прежнюю тупиковость: срок ПРОДЛЕВАЕТСЯ, если оператор
            # прислал `ttl` явно, и только молчаливый повтор (без `ttl`) остаётся
            # чистым no-op с названным остатком.
            held = f"{_SINK_SESSION_PREFIX.get(plane, '')}{name}.enabled"
            result.update(self._touch_or_report_ttl(held, ttl, requested=requested_ttl, expected=enabled))
        return result

    def _touch_or_report_ttl(
        self,
        session_key: str,
        ttl: float | None,
        *,
        requested: bool,
        expected: bool | None = None,
    ) -> dict:
        """Ответ про срок ключа, состояние которого команда не изменила.

        Task 5.8 завела здесь честный отчёт («срок НЕ продлён, остаток такой-то»),
        Task 5.10.d — сам путь продления. Различие намеренное и держится на
        **явности запроса**, а не на факте правки:

          * оператор прислал ``ttl`` — он просит именно срок, и повтор команды на
            уже снятом приёмнике продлевает его. Иначе продление приходилось бы
            выражать через ``config.reload``, то есть через другую команду с
            другим синтаксисом — резидуал T3 из 5.8;
          * ``ttl`` не прислан — это повтор по инерции, и молча передвигать чужой
            дедлайн он не вправе: «включил DEBUG и забыл» вернулось бы через
            заднюю дверь, стоит поставить такую команду в цикл опроса.

        ``expected`` — состояние, которого команда ДОБИВАЛАСЬ. Продлевать можно
        только срок ТОГО ЖЕ состояния (замечание 4 ревью 5.10): живьём
        ``sink.enable module_camera ttl=600`` на провалившемся возврате продлевал
        срок записи **disable** с 30 до 600 секунд — оператор просил временно
        вернуть канал, а команда в двадцать раз продлила его отсутствие и
        рапортовала ``ttl_extended: true`` внутри ``success: false``.

        Пусто, если сессия ключа не держит: поле-заглушка про несуществующий срок
        читалось бы как «бессрочно», то есть как ответ.
        """
        from ..configs.observability_layers import flatten_section, process_observability_layers

        layers = process_observability_layers(self._services)
        with layers.lock:
            if session_key not in layers.session_keys():
                return {}
            held_value = flatten_section(layers.session).get(session_key)
            mismatch = expected is not None and bool(held_value) is not bool(expected)
            if not requested or mismatch:
                if not layers.session_has_deadline(session_key):
                    return {}
                note = {
                    "session_key_held": session_key,
                    "expires_in_sec": layers.session_expires_in(session_key),
                    "ttl_hint": ("команда ничего не изменила и срок НЕ продлён; продлить — та же команда с явным ttl"),
                }
                if mismatch:
                    note["ttl_hint"] = (
                        f"сессия держит противоположное состояние (enabled={bool(held_value)}), "
                        "и срок этой записи НЕ продлён: продлевать можно только то, чего команда добилась"
                    )
                return note
            layers.session_touch((session_key,), ttl, origin=_ORIGIN_SINK)
            answer = self._session_ttl_answer(session_key)
        answer["session_key_held"] = session_key
        answer["ttl_extended"] = True
        return answer

    def _session_ttl_answer(self, session_key: str) -> dict:
        """Поля ответа про срок жизни только что записанного ключа L3 (Task 5.8)."""
        from ..configs.observability_layers import process_observability_layers
        from ..managers.observability_ttl import ttl_enforced

        svc = self._services
        layers = process_observability_layers(svc)
        remaining = layers.session_expires_in(session_key)
        enforced = ttl_enforced(svc)
        answer: dict = {
            # None = бессрочно. Заявляется всегда, потому что «вечно» — это
            # решение, а не то, что должно выясняться по отсутствию поля.
            "ttl_sec": remaining,
            "expires_in_sec": remaining,
            "ttl_enforced": enforced,
        }
        if remaining is not None and not enforced:
            answer["ttl_warning"] = (
                "срок записан, но авто-возврат не сработает: у процесса не идёт такт heartbeat "
                "(heartbeat_interval <= 0 либо нет worker_manager)"
            )
        return answer

    def _cmd_observability_persist(self, data=None, **kwargs) -> dict:
        """Закрепить рантайм-правки (L3) в спутнике рецепта — ОТДЕЛЬНОЕ явное действие.

        Почему не «каждая ручка сразу пишет в рецепт», как звучало исходное
        требование: тогда любая отладочная сессия навсегда меняет рецепт, и после
        каждого захода в ``git diff`` мусор. Плюс за файлом следит watcher — запись
        на каждое нажатие дала бы ещё и петлю применений поверх порчи файла.

        Пишется **спутник** ``recipes/<имя>.observability.yaml``, а не сам рецепт:
        «пишет человек» и «пишет машина» разведены по файлам, а не по аккуратности
        сериализатора — она в этом проекте уже подводила (GUI-save стёр комментарии
        ``system.yaml``). Файл человека не изменяется ни на байт.

        После успешной записи ключи ПЕРЕЕЗЖАЮТ из L3 в L2 в памяти: действующее
        состояние не меняется, но ``introspect.observability`` начинает честно
        говорить ``recipe`` вместо ``session`` — иначе оператор видел бы «держится
        сессией» у того, что уже сохранено, и сбросил бы это по ошибке.

        Параметры: ``recipe_path`` (по умолчанию — из конфига процесса).
        """
        from ..configs.observability_companion import persist_session_to_companion
        from ..configs.observability_layers import (
            RECIPE_PATH_CONFIG_KEY,
            process_observability_layers,
            read_process_config,
        )

        args = self._merge_args(data, kwargs)
        svc = self._services
        recipe_path = args.get("recipe_path") or read_process_config(svc, RECIPE_PATH_CONFIG_KEY)
        layers = process_observability_layers(svc)

        from ..configs.observability_audit import ACTION_PERSIST
        from ..configs.observability_layers import LAYER_RECIPE, flatten_section, layer_merge

        # Блокер ревью 5.8: снимок → запись файла → переезд ключей → обнуление L3
        # держатся ОДНИМ критическим блоком. Иначе правка, сделанная между снимком
        # и `session = {}`, пропадала бы вместе с чужим сохранением, а сохранённый
        # ключ мог бы вернуться подметальщиком по сроку, который снимали не с него.
        # Запись файла внутри лока намеренна: persist редок, а разрыв тут дороже.
        with layers.lock:
            session = dict(layers.session)
            try:
                report = persist_session_to_companion(recipe_path, svc.name, session)
            except Exception as exc:  # noqa: BLE001 — «сохранить не сохранило» обязано быть слышно
                return {"success": False, "process": svc.name, "reason": f"запись спутника не удалась: {exc}"}
            if not report.get("success"):
                return {**report, "process": svc.name}

            # Task 5.8: ключи уезжают в L2 — файл, у которого срока нет по построению.
            # Снимаем сроки ЯВНО и перечисляем снятые в ответе: «сохранил, а оно через
            # пять минут откатилось» — ровно тот отказ, который выглядит как отказ
            # сохранения и уводит поиск не туда.
            ttl_cleared = list(layers.session_forget_expiry(flatten_section(session).keys()))
            moved = sorted(flatten_section(session).keys())
            # Мерж — `layer_merge` (правило Г3), а не канон: сессия НОВЕЕ рецепта,
            # и её `{}` — владение. С каноническим переезд L3→L2 воскрешал ключи
            # рецепта прямо в памяти, то есть «сохранить» МЕНЯЛО действующее
            # состояние, обещая обратное (ревью корзины 2, находка Ф-1).
            layers.replace_layer(
                LAYER_RECIPE,
                layer_merge(layers.recipe, session),
                source=report["path"],
                origin=_ORIGIN_PERSIST,
            )
            layers.session = {}
        # Task 5.9: переезд L3 → L2 записывается ОДНОЙ записью и именно здесь —
        # намерение известно только команде. `session_forget_expiry` сам не пишет:
        # его зовут двое с разными намерениями, и общая запись соврала бы одному.
        layers.audit.record(ACTION_PERSIST, origin=_ORIGIN_PERSIST, keys=moved, ttl_cleared=ttl_cleared)
        # Ревью 5.12 (замечание 6): watcher слоя L2 поднимается только на boot и
        # при switch, а спутника до первого «сохранить» не существует — значит
        # правки только что созданного файла не подхватывались бы до следующего
        # switch. Пере-вооружаем наблюдателя здесь; у процессов без него (все
        # дети — watcher живёт на оркестраторе) метода нет, и это не отказ.
        rearm = getattr(svc, "_start_recipe_observability_watcher", None)
        watcher_rearmed = False
        if callable(rearm):
            try:
                rearm(layers)
                watcher_rearmed = True
            except Exception as exc:  # noqa: BLE001 — файл записан, отказ вооружения не отменяет успех
                svc._log_error(f"[observability] L2-watcher не пере-вооружён после сохранения: {exc}")
        return {
            **report,
            "process": svc.name,
            "session_keys": list(layers.session_keys()),
            # Что перестало быть временным. Пустой список = сохранённые правки и
            # так были бессрочными (ttl=0), а не «сроки не снялись».
            "ttl_cleared": ttl_cleared,
            # Наблюдает ли кто-то за только что записанным файлом. False у детей —
            # это норма (watcher один, на оркестраторе), но молчать об этом нельзя:
            # иначе «правлю спутник, ничего не происходит» выясняется чтением кода.
            "watcher_rearmed": watcher_rearmed,
        }

    def _apply_telemetry_section(
        self,
        section: dict,
        *,
        source: str,
        mode: str,
        ttl: float | None,
        origin: str,
    ) -> tuple[dict, float | None]:
        """Влить секцию ``telemetry`` в слой и применить её оттуда (Task 5.10.f/g).

        ОБЕ под-секции идут одним путём — через слои: правка переживает
        ``config.reload`` и возвращается по сроку. До 5.10 они применялись к
        получателям напрямую, и следствие было ровно тем же, что у логов до
        5.12: файловый reload молча стирал ручку оператора, а срока у неё не
        было вовсе.

        Разница между ними — только в ФОРМЕ хранения в слое (см.
        ``TELEMETRY_LAYERED_SUBSECTION`` и ``OPAQUE_LAYER_PATHS``): ``publish``
        раскладывается по ключам, ``throttle`` лежит одним непрозрачным листом,
        потому что точки внутри его паттернов — часть имени, а не разделитель
        пути. Наружу это различие видно одним полем: у троттла срок один на всю
        дельту, а не свой у каждого правила.

        ``mode`` управляет тем, как правка ВХОДИТ В СЛОЙ, а не тем, как она
        ложится на получателя: к получателю результат всегда применяется
        собранным из слоёв (дельта поверх живого не умеет выразить удаление, а
        удаление здесь — основная операция).

        Содержимое секции здесь НЕ судится: у метода два вызывающих, и оба —
        обработчики команд, которые судят его до любой записи (Task 2.1, см.
        :func:`~..configs.observability_layers.validate_telemetry_section`).
        """
        from ..configs.observability_layers import process_observability_layers
        from ..managers.observability_reload import apply_telemetry_layers, telemetry_targets
        from ..managers.telemetry_reload import VALID_MODES

        svc = self._services
        if mode not in VALID_MODES:
            # Отказ ДО записи в слой: иначе правка уже лежала бы в L3 и
            # применилась бы следующей пересборкой — отказ был бы ложным.
            return {"error": f"неизвестный режим {mode!r}; допустимы {'|'.join(VALID_MODES)}"}, None

        applied: dict = {}
        ttl_sec: float | None = None
        layered = {k: v for k, v in section.items() if k in ("publish", "throttle")}
        if layered:
            layers = process_observability_layers(svc)
            with layers.lock:
                ttl_sec = self._merge_telemetry_layer(layers, layered, source=source, mode=mode, ttl=ttl, origin=origin)
                out = apply_telemetry_layers(
                    layers,
                    log_info=getattr(svc, "_log_info", None),
                    **telemetry_targets(svc),
                    origin=origin,
                )
            if out:
                applied.update(out)
        return applied, ttl_sec

    def _record_sink_in_session(
        self,
        plane: str,
        name: str,
        enabled: bool,
        ttl: float | None = None,
    ) -> str | None:
        """Записать снятие/возврат приёмника в слой L3. Возвращает ключ или None.

        Task 5.10.b: декларативно выразимы ВСЕ ТРИ плоскости. До неё
        ``expand_observability`` клал ``channels`` только под ``logger``, и на
        двух плоскостях из трёх команда работала, а пережить `config.reload` не
        могла — снятый `errors_file` воскресал молча. Путь ключа повторяет путь
        секции конфига (``errors.channels…`` / ``stats.channels…``), чтобы у
        одного снятия не завелось двух написаний: сброс, provenance и persist
        адресуют ровно тот ключ, что виден в файле.

        ``ttl=None`` → действующая политика слоёв (Task 5.8), а не «навсегда».
        """
        prefix = _SINK_SESSION_PREFIX.get(plane)
        if prefix is None:
            return None
        from ..configs.observability_layers import process_observability_layers

        key = f"{prefix}{name}.enabled"
        process_observability_layers(self._services).session_set(key, bool(enabled), ttl, origin=_ORIGIN_SINK)
        return key

    def _cmd_logger_sink_tail(self, data=None, **kwargs) -> dict:
        """Прочитать хвост приёмника, хранящего записи у себя (2.9).

        Единственный способ достать записи процесса **ретроспективно**: живой
        хвост (``log.tail.subscribe``) — подписка, и кто не подписался заранее,
        прошлое не увидит; ``ObservabilityStore`` — уже диск.

        Параметры: ``sink`` (имя, обяз.), ``limit`` (сколько последних; без него
        — всё кольцо), ``manager``: ``logger`` (дефолт) | ``error`` | ``stats``.

        Whitelist менеджеров — тот же и по той же причине, что у sink-control:
        ``read_sink_tail`` поднят в ``ChannelRoutingManager``, а его унаследовал
        и ``RouterManager``, который наблюдаемостью не является вовсе.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        name = str(args.get("sink") or args.get("name") or "").strip()
        if not name:
            return {"success": False, "reason": "sink (имя канала) обязателен"}

        plane = str(args.get("manager") or "logger").strip().lower()
        attr = _SINK_ADDRESSABLE_MANAGERS.get(plane)
        if attr is None:
            allowed = "|".join(sorted(_SINK_ADDRESSABLE_MANAGERS))
            return {
                "success": False,
                "reason": f"manager={plane!r} не адресуем командой sink-control; допустимы {allowed}",
                "process": svc.name,
            }

        target = getattr(svc, attr, None)
        if target is None or not hasattr(target, "read_sink_tail"):
            return {"success": False, "reason": f"{attr} недоступен", "process": svc.name}

        limit = args.get("limit")
        result = target.read_sink_tail(name, limit)
        records = result.get("records")
        if records is not None:
            result["records"] = [_boundary_safe(record) for record in records]
        result["manager"] = plane
        result["process"] = svc.name
        return result

    def _cmd_log_tail_subscribe(self, data=None, **kwargs) -> dict:
        """Подписать адрес на LogRecord'ы процесса с level ≥ порога (Ф1 Task 1.5).

        Ставит RouterPushChannel как tap на logger (и, если есть, error) процесса:
        каждая запись ≥ ``level`` пушится ``targets=[subscriber]`` + ``queue_type=system``
        → мост 1.1b → внешний driver (events()). Идемпотентно по имени tap'а.

        Параметры (data): ``subscriber`` (адрес получателя, обяз.), ``level`` (по
        умолчанию "ERROR"), ``command`` (поле command пуша, по умолчанию "log.record").
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        subscriber = str(args.get("subscriber") or "").strip()
        if not subscriber:
            return {"success": False, "reason": "subscriber (адрес получателя) обязателен"}
        # Ф3.1: имя уровня проверяется, а не только поднимается в регистр.
        # Прежде опечатка (или каноничное чужое "FATAL") давала порог «пропускать
        # всё» при ответе success=true с эхом запрошенного уровня — подписчик
        # получал firehose и был уверен, что подписан на ошибки. Образец отказа —
        # `health.report` ниже; расхождение двух команд одной поверхности было
        # тем самым «дефектом на одном пути из трёх».
        from multiprocess_framework.modules.channel_routing_module.levels import (
            LEVEL_ORDER,
            normalize_level_name,
        )

        level = normalize_level_name(args.get("level") or "ERROR")
        if level is None:
            return {
                "success": False,
                "reason": f"неизвестный level '{args.get('level')}' ({'|'.join(LEVEL_ORDER)})",
            }
        command = str(args.get("command") or "log.record")

        router = getattr(svc, "router_manager", None)
        if router is None:
            return {"success": False, "reason": "router_manager недоступен"}
        logger = getattr(svc, "logger_manager", None)
        if logger is None or not hasattr(logger, "add_tap"):
            return {"success": False, "reason": "logger_manager недоступен"}

        from multiprocess_framework.modules.logger_module import RouterPushChannel

        tap_name = self._log_tap_name(subscriber)
        # Отдельные push-каналы на logger и error (у каждого свой реестр tap'ов).
        installed = []
        for mgr in self._log_tail_managers():
            channel = RouterPushChannel(
                tap_name,
                router=router,
                subscriber=subscriber,
                sender=svc.name,
                command=command,
            )
            mgr.add_tap(channel, min_level=level, name=tap_name)
            installed.append(getattr(mgr, "manager_name", mgr.__class__.__name__))

        if not installed:
            return {"success": False, "reason": "нет менеджеров логов с поддержкой tap"}
        return {
            "success": True,
            "process": svc.name,
            "subscriber": subscriber,
            "level": level,
            "tap": tap_name,
            "managers": installed,
        }

    def _cmd_log_tail_unsubscribe(self, data=None, **kwargs) -> dict:
        """Снять подписку на tail логов (по subscriber или явному tap-имени)."""
        args = self._merge_args(data, kwargs)
        svc = self._services
        subscriber = str(args.get("subscriber") or "").strip()
        tap_name = str(args.get("tap") or "").strip() or (self._log_tap_name(subscriber) if subscriber else "")
        if not tap_name:
            return {"success": False, "reason": "subscriber или tap обязателен"}
        removed = False
        for mgr in self._log_tail_managers():
            removed = mgr.remove_tap(tap_name) or removed
        return {"success": bool(removed), "process": svc.name, "tap": tap_name}

    def _cmd_observability_tail_subscribe(self, data=None, **kwargs) -> dict:
        """Подписать GUI-адрес на live-хвост наблюдаемости процесса (Ф5.20b).

        Делегирует в ProcessModule.subscribe_observability_tail: ставит форвардер
        (drain log/stats) + error-tap'ы (write-through) → адресный push
        ``command="observability.record"`` на подписчика. Живой хвост вкладок
        Логи/Ошибки/Статистика (Ф5.19). Идемпотентно по подписчику.

        Параметры (data): ``subscriber`` (адрес GUI-процесса, обяз.), ``level``
        (порог tap'ов — Ф6.х.5: прежде порог был захардкожен в проводке, и хвост
        молчал на здоровом стенде).

        A1: ``level`` НЕ подставляется здесь. Дефолт "ERROR" живёт в одной
        позиции — :meth:`ProcessModule.subscribe_observability_tail`; вторая
        копия константы означала бы, что смена дефолта в одном месте молча не
        доедет через другое. Здесь только нормализация регистра.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        subscriber = str(args.get("subscriber") or "").strip()
        if not subscriber:
            return {"success": False, "reason": "subscriber (адрес получателя) обязателен"}
        if not hasattr(svc, "subscribe_observability_tail"):
            return {"success": False, "reason": "процесс не поддерживает observability-tail"}
        raw_level = args.get("level")
        level = str(raw_level).upper() if raw_level else None
        # Задача 5.6: намерение «оптовая раздача» едет НА ПРОВОДЕ. Процесс не может
        # вывести его из содержимого команды — брокер разворачивает `subscribe_all`
        # в те же самые `observability.tail.subscribe`, и до 5.6 оптовая раздача
        # молча понижала прицельный порог (блокер Н2-1). Отсутствие ключа = прицельная
        # подписка: так ведут себя все существующие вызывающие, и их поведение не
        # меняется молчанием.
        wholesale = str(args.get("scope") or "").strip().lower() == "all"
        return svc.subscribe_observability_tail(subscriber, level=level, wholesale=wholesale)

    def _cmd_observability_tail_unsubscribe(self, data=None, **kwargs) -> dict:
        """Снять подписку на live-хвост наблюдаемости (форвардер + error-tap'ы), F1: per-subscriber.

        Параметры (data): ``subscriber`` — снять форвардер ТОЛЬКО этого подписчика
        (форвардеры прочих продолжают работать). Пусто → снять всех (legacy/teardown).
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        if not hasattr(svc, "unsubscribe_observability_tail"):
            return {"success": False, "reason": "процесс не поддерживает observability-tail"}
        subscriber = str(args.get("subscriber") or "").strip() or None
        # Задача 5.6 (Н2-2): маркер оптовости — тот же, что у подписки.
        wholesale = str(args.get("scope") or "").strip().lower() == "all"
        return svc.unsubscribe_observability_tail(subscriber, wholesale=wholesale)

    @staticmethod
    def _log_tap_name(subscriber: str) -> str:
        """Детерминированное имя tap'а по подписчику (идемпотентность подписки)."""
        return f"log_tail::{subscriber}"

    def _log_tail_managers(self) -> list:
        """Менеджеры логов процесса, поддерживающие tap (logger + error, если есть)."""
        svc = self._services
        managers = []
        for attr in ("logger_manager", "error_manager"):
            mgr = getattr(svc, attr, None)
            if mgr is not None and hasattr(mgr, "add_tap"):
                managers.append(mgr)
        return managers

    # ========================================================================
    # HEALTH — наблюдаемость отказов (Ф2 Task 2.1)
    # ========================================================================

    def _register_health_commands(self) -> None:
        """Зарегистрировать health.report / health.status / diag.thread_raise / diag.warn.

        ``health.report`` — диагностический впрыск health-события в процесс: даёт
        детерминированный способ проверить канал наблюдаемости (report_error →
        heartbeat → state-дерево → driver), не дожидаясь реального отказа железа.
        ``health.status`` — прочитать текущий снапшот здоровья процесса.

        ``diag.*`` (Ф1.1 / C3) — тот же приём для процессных хуков: впрыснуть
        НАСТОЯЩЕЕ исключение потока и НАСТОЯЩИЙ ``warnings.warn``, а не сымитировать
        их вызовом ``report_error``. Имитация проверила бы дорогу от хука вниз и
        промолчала бы ровно о том, ради чего механизм заведён: стоит ли хук в
        слоте интерпретатора. Регистрируются здесь, вместе с ``health.*``, потому
        что предмет один — наблюдаемость отказов, и два места регистрации одной
        поверхности однажды разъедутся.
        """
        cm = self._services.command_manager
        if not cm:
            return
        specs = [
            (
                "health.report",
                self._cmd_health_report,
                "Диагностика: впрыснуть health-событие (report_error) — проверка канала наблюдаемости",
            ),
            (
                "health.status",
                self._cmd_health_status,
                "Текущий снапшот здоровья процесса (status/errors/last_error)",
            ),
        ]
        for name, handler, desc in specs:
            cm.register_command(name, handler, metadata={"description": desc}, tags=["system", "health"])
        diag_specs = [
            (
                "diag.thread_raise",
                self._cmd_diag_thread_raise,
                "Диагностика: поднять поток, бросающий RuntimeError — проверка threading.excepthook",
            ),
            (
                "diag.warn",
                self._cmd_diag_warn,
                "Диагностика: позвать warnings.warn — проверка warnings.showwarning",
            ),
        ]
        for name, handler, desc in diag_specs:
            cm.register_command(name, handler, metadata={"description": desc}, tags=["system", "diagnostics"])
        self._services._log_debug(
            "Встроенные команды health.report/status и diag.thread_raise/warn зарегистрированы",
            module="lifecycle",
        )

    def _cmd_health_report(self, data=None, **kwargs) -> dict:
        """Впрыснуть синтетическую ошибку в HealthState процесса (диагностика).

        data: ``context`` (сайт-тег, по умолч. "diagnostics"), ``message`` (текст),
        ``status`` (опц.: перевести процесс в degraded/failed после впрыска),
        ``level`` (опц.: DEBUG|INFO|WARNING|ERROR|CRITICAL — ДОПОЛНИТЕЛЬНО провести
        сообщение через штатный лог-канал процесса ``_log_<level>``).

        ``level`` делает проверяемыми ВСЕ плоскости наблюдаемости, а не только
        health→state: запись уходит через ObservableMixin в LoggerManager/ErrorManager
        → live-хвосты (``log.tail``/``observability.tail``) получают детерминированное
        событие. Без ``level`` — прежнее поведение (только health-state).
        """
        args = self._merge_args(data, kwargs)
        context = str(args.get("context") or "diagnostics")
        message = str(args.get("message") or "synthetic health event")

        from ..health import HealthSelfTestError, get_or_create_health_state

        state = get_or_create_health_state(self._services)
        state.report_error(HealthSelfTestError(message), context=context)

        log_emitted = False
        level = str(args.get("level") or "").upper()
        if level:
            log_fn = getattr(self._services, f"_log_{level.lower()}", None)
            if not callable(log_fn):
                return {
                    "success": False,
                    "process": self._services.name,
                    "reason": f"неизвестный level '{level}' (DEBUG|INFO|WARNING|ERROR|CRITICAL)",
                }
            # Маркер дедупа ПУТЕЙ (Task 1.3a): инцидент уже записан плоскостью
            # ошибок строкой выше (``state.report_error``), и эта строка — ВТОРАЯ
            # дорога того же инцидента. В журнал она идёт как прежде (для того
            # ``level`` и заведён — провести событие через штатный лог-канал и
            # live-хвосты), но второй строкой в стор не ложится: замер до правки
            # давал на одну команду ТРИ строки стора.
            log_fn(f"[health.report] {message}", module="diagnostics", **{ORIGIN_FIELD: ORIGIN_ERROR_MANAGER})
            log_emitted = True

        status = args.get("status")
        if status:
            try:
                state.set_status(str(status), reason=f"health.report: {message}")
            except ValueError:
                return {
                    "success": False,
                    "process": self._services.name,
                    "reason": f"неизвестный status '{status}' (ok|degraded|failed)",
                }

        return {
            "success": True,
            "process": self._services.name,
            "errors": state.error_count,
            "log_emitted": log_emitted,
        }

    def _cmd_health_status(self, data=None, **kwargs) -> dict:
        """Вернуть снапшот здоровья процесса (status/errors/last_error/...)."""
        from ..health import get_or_create_health_state

        state = get_or_create_health_state(self._services)
        return {"success": True, "process": self._services.name, "health": state.snapshot()}

    def _cmd_diag_thread_raise(self, data=None, **kwargs) -> dict:
        """Поднять поток, который бросит ``RuntimeError`` — проверка ``threading.excepthook``.

        data: ``message`` (текст исключения), ``thread_name`` (имя потока, по
        умолчанию :data:`DIAG_THREAD_NAME` — оно же приезжает в ``extra.context.thread``
        записи плоскости ошибок, поэтому имя стоит задавать своё, когда проверок
        несколько подряд).

        Ждёт поток :data:`DIAG_JOIN_TIMEOUT_SEC` секунд и возвращает ``joined``:
        предел ожидания — часть ОТВЕТА, а не молчаливый потолок. ``joined=false``
        означает «счётчик в ответе может отставать», и без этого признака
        отставание читалось бы как «хук не сработал».
        """
        from ...logger_module.core.process_hooks import installed_hooks

        args = self._merge_args(data, kwargs)
        hooks = installed_hooks()
        if hooks is None:
            # Не KeyError и не ноль: «хуков нет» и «событий не было» — разные
            # факты, и ноль вместо отказа отправил бы читателя искать дефект
            # в дороге доставки вместо отсутствующей установки.
            return {
                "success": False,
                "process": self._services.name,
                "reason": "процессные хуки не установлены — считать событие некому",
            }

        message = str(args.get("message") or "diagnostic thread exception")
        thread_name = str(args.get("thread_name") or DIAG_THREAD_NAME)

        def _raise_diagnostic_error() -> None:
            raise RuntimeError(message)

        thread = threading.Thread(target=_raise_diagnostic_error, name=thread_name, daemon=True)
        thread.start()
        thread.join(DIAG_JOIN_TIMEOUT_SEC)
        joined = not thread.is_alive()
        return {
            "success": True,
            "process": self._services.name,
            "thread": thread_name,
            "joined": joined,
            # Ревью Ф0: потолок ожидания — часть ОТВЕТА, читается эффективным
            # значением константы, а не задокументирован отдельно молча. Без
            # этого ключа «не дождались» и «дождались, но заняло 2 с» неотличимы
            # от «дождались мгновенно» — ключ называет сам предел.
            "join_timeout_sec": DIAG_JOIN_TIMEOUT_SEC,
            "thread_exceptions": hooks.counters()["thread_exceptions"],
        }

    def _cmd_diag_warn(self, data=None, **kwargs) -> dict:
        """Позвать ``warnings.warn`` — проверка ``warnings.showwarning``.

        data: ``message`` (текст), ``category`` (имя класса-предупреждения из
        ``builtins``, дефолт ``UserWarning``). Неизвестное имя — адресный отказ,
        а не молчаливая подмена на ``UserWarning``: подмена дала бы «success» на
        опечатке в имени категории.

        Фильтры ``warnings`` команда НЕ трогает. Следствие названо, а не
        умолчано: под штатными фильтрами повторный ``warn`` с тем же текстом из
        той же строки кода машинерия ``warnings`` подавляет своим реестром, и
        ``warnings_captured`` в ответе тогда не вырастет. Число в ответе именно
        поэтому и возвращается — по нему видно, состоялось событие или нет.
        """
        from ...logger_module.core.process_hooks import installed_hooks

        args = self._merge_args(data, kwargs)
        hooks = installed_hooks()
        if hooks is None:
            return {
                "success": False,
                "process": self._services.name,
                "reason": "процессные хуки не установлены — считать событие некому",
            }

        category_name = str(args.get("category") or "UserWarning")
        category = getattr(builtins, category_name, None)
        if not (isinstance(category, type) and issubclass(category, Warning)):
            return {
                "success": False,
                "process": self._services.name,
                "reason": f"неизвестная категория '{category_name}' (имя класса-предупреждения из builtins)",
            }

        message = str(args.get("message") or "diagnostic warning")
        # ``stacklevel=1`` (эта строка), а не «свалить на вызывающего»: у
        # синтетического впрыска источник — сама команда. С ``stacklevel=2``
        # запись приезжала с адресом внутренностей диспетчера
        # (``dispatch_module/core/dispatcher.py:413`` — воспроизведено прогоном),
        # то есть указывала оператору на невиновного.
        warnings.warn(message, category, stacklevel=1)
        return {
            "success": True,
            "process": self._services.name,
            "category": category_name,
            "warnings_captured": hooks.counters()["warnings_captured"],
        }

    # ========================================================================
    # WIRE COMMANDS — runtime-настройка SHM-каналов
    # ========================================================================

    def _register_wire_commands(self) -> None:
        """Зарегистрировать wire.configure / wire.deconfigure."""
        cm = self._services.command_manager
        if not cm:
            return

        cm.register_command(
            "wire.configure",
            self._cmd_wire_configure,
            metadata={"description": "Настроить wire middleware (SHM sender/receiver)"},
            tags=["system"],
        )
        cm.register_command(
            "wire.deconfigure",
            self._cmd_wire_deconfigure,
            metadata={"description": "Удалить wire middleware"},
            tags=["system"],
        )
        self._services._log_debug(
            "Встроенные команды wire.configure/deconfigure зарегистрированы",
            module="lifecycle",
        )

    def _cmd_wire_configure(self, data=None, **kwargs) -> dict:
        """Настроить wire middleware: создать FrameShmMiddleware и подключить к router.

        Параметры в data:
            wire_key: уникальный ключ wire
            role: "sender" или "receiver"
            shm_name: имя SHM-слота
            shm_owner: имя процесса-владельца SHM
            buffer_slots: глубина кольца SHM-слотов per-camera (Ф7 G.4.b; None → авто:
                DEFAULT_FRAME_RING_DEPTH = 8, Task 4.7c).
        """
        if isinstance(data, dict):
            kwargs.update(data)

        wire_key = kwargs.get("wire_key", "")
        role = kwargs.get("role", "")
        shm_name = kwargs.get("shm_name", "")
        shm_owner = kwargs.get("shm_owner", "")
        # Ф7 G.4.b: buffer_slots ЗАДАёт глубину кольца per-camera. Task 4.7c: гейта
        # FW_QOS_PROFILES нет — применяется всегда (None/0 → DEFAULT_FRAME_RING_DEPTH в middleware).
        buffer_slots = kwargs.get("buffer_slots")

        if not wire_key or not role:
            return {"success": False, "reason": "wire_key и role обязательны"}
        if role not in ("sender", "receiver"):
            return {"success": False, "reason": f"неизвестная role: {role}"}
        if not self._services.router_manager:
            return {"success": False, "reason": "router_manager недоступен"}

        # Ф7 G.4.d (B-7): re-issue на switch/restart шлёт wire.configure с ТЕМ ЖЕ
        # wire_key (_reissue_wires_for). Чисто ЗАМЕНЯЕМ: снять старый middleware с
        # router + освободить его ресурсы ДО создания нового — иначе старый остаётся
        # зарегистрирован (двойная обработка кадров) и держит стейл handle-cache
        # (замороженные handles на старый регион = «перепутанные»/зависшие кадры после
        # switch). Это и есть безопасный refresh handles получателя на switch, без
        # кросс-процессного дренажа живой очереди (тот роняет и валидные кадры).
        if wire_key in self._wire_middlewares:
            self._teardown_wire_middleware(wire_key)
            self._services._log_info(
                f"wire.configure: заменяю существующий wire '{wire_key}' (re-issue/switch)",
                module="wire",
            )

        # Получить memory_manager
        mm = self._services.memory_manager
        if mm is None and self._services.shared_resources:
            mm = getattr(self._services.shared_resources, "memory_manager", None)

        from multiprocess_framework.modules.router_module.middleware.frame_shm_middleware import (
            FrameShmMiddleware,
        )

        mw = FrameShmMiddleware(
            memory_manager=mm,
            owner=shm_owner,
            slot=shm_name,
            coll=buffer_slots,  # Ф7 G.4.b: глубина кольца per-camera из рецепта (None → авто)
            # M2b: без log_error громкий pickle-fallback (G.3d) на wire-пути был мёртв.
            log_error=lambda m: self._services._log_error(m, module="wire"),
        )

        # Подключить middleware к router
        if role == "sender":
            self._services.router_manager.add_send_middleware(mw.on_send)
            # Ф7 G.6 (F5): счётчик границ агрегируется в RouterManager.get_stats()
            # (introspect.router_stats) — только на send-стороне, receiver границу
            # не пересекает повторно (см. класс-докстринг FrameShmMiddleware).
            self._services.router_manager.register_frame_middleware(mw)
        else:
            self._services.router_manager.add_receive_middleware(mw.on_receive)

        # Сохранить для последующего удаления
        self._wire_middlewares[wire_key] = (mw, role)

        self._services._log_info(
            f"wire.configure: middleware подключён — wire_key={wire_key}, role={role}, shm={shm_owner}/{shm_name}",
            module="wire",
        )
        return {"success": True, "wire_key": wire_key, "role": role}

    def _teardown_wire_middleware(self, wire_key: str) -> bool:
        """Снять wire-middleware с router + освободить его ресурсы (SHM, handle-cache).

        Общий cleanup для ``wire.deconfigure`` И для чистой ЗАМЕНЫ на ``wire.configure``
        с уже существующим ``wire_key`` (re-issue на switch/restart, Ф7 G.4.d / B-7):
        иначе старый middleware остаётся зарегистрирован в router'е (его ``on_receive``/
        ``on_send`` продолжает обрабатывать кадры = двойная обработка + замороженный
        стейл handle-cache) и течёт при каждом цикле.

        Returns:
            True — middleware был и снят; False — ``wire_key`` неизвестен.
        """
        entry = self._wire_middlewares.pop(wire_key, None)
        if entry is None:
            return False

        mw, role = entry
        router = self._services.router_manager

        if router:
            if role == "sender":
                router.remove_send_middleware(mw.on_send)
                # H5b: снять из агрегации счётчиков (иначе утечка объектов + задвоение).
                unreg = getattr(router, "unregister_frame_middleware", None)
                if callable(unreg):
                    unreg(mw)
            else:
                router.remove_receive_middleware(mw.on_receive)

        # H5b: sender-middleware владеет SHM-блоками — освободить (иначе каждый цикл
        # configure/deconfigure копит сегменты на POSIX).
        if role == "sender":
            release_mem = getattr(mw, "release_owned_memory", None)
            if callable(release_mem):
                try:
                    release_mem()
                except Exception:  # noqa: BLE001 — teardown не критичен
                    pass

        # Ф7 G.3: закрыть кэш SHM-handles читателя (если включён) — на switch старые
        # сегменты освобождаются, новые имена owner+incarnation откроются заново.
        close_cache = getattr(mw, "close_handle_cache", None)
        if callable(close_cache):
            try:
                close_cache()
            except Exception:  # noqa: BLE001 — teardown не критичен
                pass
        return True

    def _cmd_wire_deconfigure(self, data=None, **kwargs) -> dict:
        """Удалить wire middleware из router.

        Параметры в data:
            wire_key: ключ wire для удаления
        """
        if isinstance(data, dict):
            kwargs.update(data)

        wire_key = kwargs.get("wire_key", "")
        if not wire_key:
            return {"success": False, "reason": "wire_key обязателен"}

        if not self._teardown_wire_middleware(wire_key):
            self._services._log_warning(
                f"wire.deconfigure: wire_key '{wire_key}' не найден в _wire_middlewares",
                module="wire",
            )
            return {
                "success": True,
                "wire_key": wire_key,
                "note": "уже удалён или не существовал",
            }

        self._services._log_info(
            f"wire.deconfigure: middleware удалён — wire_key={wire_key}",
            module="wire",
        )
        return {"success": True, "wire_key": wire_key}

    # ========================================================================
    # RELAY (Ф1 Task 1.7: хаб-релей недоставляемых push'ей к внешним подписчикам)
    # ========================================================================

    def _register_relay_commands(self) -> None:
        """Зарегистрировать router.relay — приём билета от RouterManager._relay_via_hub.

        Дочерний процесс не может доставить push внешнему подписчику (канал
        'backend_ctl' живёт только в router'е хаба) и однократно пересылает билет
        сюда. Обработчик просто отправляет билет СВОИМ router'ом — дальше работает
        мост 1.1b (_deliver_by_targets → канал). Команда generic и есть у всех
        процессов, но реально relay адресуется хабу (ProcessManager).
        """
        cm = self._services.command_manager
        if not cm:
            return
        cm.register_command(
            "router.relay",
            self._cmd_router_relay,
            metadata={
                "description": "Переслать недоставляемый push-билет своим router'ом (хаб-релей к внешним подписчикам)",
                "manages_own_reply": True,  # fire-and-forget: инициатору ничего не едет
            },
            tags=["system"],
        )

    def _cmd_router_relay(self, data=None, **kwargs) -> dict:
        """Отправить чужой билет своим router'ом (fire-and-forget, без reply).

        Билет уже помечен ``_relayed=True`` отправителем (страховкой ставим и здесь):
        если и наш router доставить не сможет — билет дропнется, второго relay не будет.
        """
        ticket = (data or {}).get("ticket")
        if not isinstance(ticket, dict) or not ticket.get("targets"):
            return {"success": False, "reason": "router.relay: нет ticket/targets"}
        router = self._services.router_manager
        if router is None:
            return {"success": False, "reason": "router.relay: router недоступен"}
        ticket.setdefault("_relayed", True)
        send_async = getattr(router, "send_async", None)
        if callable(send_async):
            send_async(ticket, priority="normal")
        else:  # тестовые/минимальные router'ы без async-очереди
            router.send(ticket)
        return {"success": True, "relayed": True}

    # ========================================================================
    # ROUTING-EPOCH (Ф3.1: probe для воспроизведения дыры + refresh-handler)
    # ========================================================================

    def _register_routing_commands(self) -> None:
        """Зарегистрировать routing.probe (диагностика) + routing.refresh (Ф3.1).

        ``routing.probe`` — детерминированный способ проверить peer→peer доставку
        после switch/restart: процесс-отправитель шлёт ``inner``-билет соседу тем
        же путём, что и обычный трафик (``send_to_process`` → RouterManager →
        _deliver_by_targets по стейл/свежей очереди). Нельзя использовать
        ``router.relay`` — он ставит ``_relayed=True`` и отключает hub-fallback,
        маскируя дыру. Результат доставки НЕ наблюдается по ack (``put_nowait`` в
        осиротевшую очередь возвращает успех) — только по downstream-эффекту у
        соседа (например health-дельта в state-дереве).

        ``routing.refresh`` — приём авторитетного снимка epoch+incarnation от хаба
        (PM). Выживший ребёнок сбрасывает локальные стейл-очереди соседей, которых
        PM пересоздал → последующий send падает в hub-relay (Ф1.7) → PM со свежим
        PSR доставит. Идемпотентно (guard epoch<=last_seen).
        """
        cm = self._services.command_manager
        if not cm:
            return
        cm.register_command(
            "routing.probe",
            self._cmd_routing_probe,
            metadata={"description": "Диагностика: отправить inner-билет соседу (peer→peer доставка после switch)"},
            tags=["system"],
        )
        cm.register_command(
            "routing.refresh",
            self._cmd_routing_refresh,
            metadata={
                "description": "Сверка снимка routing-epoch: сброс стейл-очередей соседей (Ф3.1)",
                "manages_own_reply": True,  # broadcast fire-and-forget: инициатору ничего не едет
            },
            tags=["system"],
        )
        self._services._log_debug(
            "Встроенные команды routing.probe/refresh зарегистрированы",
            module="lifecycle",
        )

    def _cmd_routing_refresh(self, data=None, **kwargs) -> dict:
        """Применить авторитетный снимок routing-epoch от хаба (Ф3.1).

        Контракт ``data``: ``epoch`` (int), ``hub`` (имя хаба), ``reason``,
        ``processes`` ({имя: {"incarnation": N}}), ``ts``. Все ветки идемпотентны:

          - ``epoch <= last_seen`` → ignored (повтор/устаревшая рассылка);
          - имя отсутствует в снимке → сбросить его локальные очереди;
          - incarnation ≠ локальной → сбросить очереди + запомнить новую;
          - свою запись и ``hub`` не трогаем (их очереди всегда валидны);
          - в конце: last_seen = epoch + счётчик ``routing_refresh_applied`` в
            своей PSR-записи.

        Ошибки не роняют message-loop: логируются и возвращают success=False.
        """
        args = self._merge_args(data, kwargs)
        svc = self._services
        sr = getattr(svc, "shared_resources", None)
        psr = getattr(sr, "process_state_registry", None) if sr is not None else None
        if psr is None:
            return {"success": False, "reason": "routing.refresh: PSR недоступен"}

        self_name = getattr(svc, "name", None)
        hub = str(args.get("hub") or "")
        try:
            epoch = int(args.get("epoch", 0) or 0)
        except (TypeError, ValueError):
            epoch = 0
        snapshot = args.get("processes")
        snapshot = snapshot if isinstance(snapshot, dict) else {}

        try:
            self_pd = psr.get_process_data(self_name)
            self_meta = getattr(self_pd, "metadata", None) if self_pd is not None else None
            last_seen = int(self_meta.get("routing_epoch", -1) or -1) if isinstance(self_meta, dict) else -1
            # Guard: устаревшая/повторная рассылка — no-op (самовосстановление
            # обеспечивает следующий полный снимок).
            if epoch <= last_seen:
                return {"success": True, "ignored": True, "epoch": epoch, "last_seen": last_seen}

            reset: list[str] = []
            for name in list(psr.get_process_names()):
                if name == self_name or name == hub:
                    continue
                pd = psr.get_process_data(name)
                meta = getattr(pd, "metadata", None) if pd is not None else None
                meta = meta if isinstance(meta, dict) else {}
                if name not in snapshot:
                    # Имя исчезло из авторитетного снимка → его очереди мертвы.
                    if psr.drop_process_queues(name):
                        reset.append(name)
                    continue
                local_inc = int(meta.get("routing_incarnation", 0) or 0)
                new_inc = int((snapshot.get(name) or {}).get("incarnation", 0) or 0)
                if new_inc != local_inc:
                    if psr.drop_process_queues(name):
                        reset.append(name)
                    meta["routing_incarnation"] = new_inc

            # Зафиксировать epoch (last_seen) + счётчик применений.
            if isinstance(self_meta, dict):
                self_meta["routing_epoch"] = epoch
                self_meta["routing_refresh_applied"] = int(self_meta.get("routing_refresh_applied", 0) or 0) + 1
            return {"success": True, "epoch": epoch, "reset": sorted(reset), "reset_count": len(reset)}
        except Exception as exc:  # noqa: BLE001 — не ронять message-loop
            # Task 1.3b: defensive-сайт — svc не гарантированно ObservableMixin,
            # поэтому report_error резолвится тем же getattr-паттерном, что и
            # раньше _log_error/error_manager (два коннектора порознь). Один
            # guarded вызов: report_error уже сам безопасен при отсутствующем
            # error-слоте, отдельный try/except вокруг track_error больше не нужен.
            report_error = getattr(svc, "report_error", None)
            if callable(report_error):
                report_error(exc, context="routing.refresh", module="lifecycle")
            return {"success": False, "reason": str(exc)}

    def _cmd_routing_probe(self, data=None, **kwargs) -> dict:
        """Отправить ``inner``-билет процессу ``target`` (peer→peer probe, Ф3.1).

        data: ``target`` (имя процесса-соседа), ``inner`` (полный билет-команда,
        доставляемый соседу «как есть»). Идёт через ``send_to_process`` —
        нормальный peer-путь, тот же, что теряется на стейл-очереди после switch.
        """
        args = self._merge_args(data, kwargs)
        target = str(args.get("target") or "").strip()
        inner = args.get("inner")
        if not target or not isinstance(inner, dict):
            return {"success": False, "reason": "routing.probe: нужны target и inner (dict)"}
        try:
            ok = self._services.send_to_process(target, inner)
        except Exception as exc:  # noqa: BLE001 — вернуть видимую ошибку инициатору
            return {"success": False, "reason": f"routing.probe: send_to_process упал: {exc}", "target": target}
        return {"success": bool(ok), "target": target}

    # ========================================================================
    # MESSAGE GUARDS (Ф4.2: реестр контрактов warn/strict + fencing-token)
    # ========================================================================

    def _routing_meta_of(self, name) -> Any:
        """metadata PSR-записи процесса ``name`` (или ``None``). Тот же путь, что у
        ``_cmd_routing_refresh``: ``routing_epoch``/``routing_incarnation`` в metadata."""
        svc = self._services
        sr = getattr(svc, "shared_resources", None)
        psr = getattr(sr, "process_state_registry", None) if sr is not None else None
        if psr is None or not name:
            return None
        try:
            pd = psr.get_process_data(name)
            meta = getattr(pd, "metadata", None) if pd is not None else None
            return meta if isinstance(meta, dict) else None
        except Exception:  # noqa: BLE001 — PSR-сбой не должен ронять проводку/приём
            return None

    def _get_own_fence(self) -> tuple:
        """(own_incarnation | None, own_epoch | None) для штампа отправителя.

        Свой incarnation проставлен при spawn (bundle_builder), epoch растёт с каждым
        применённым ``routing.refresh`` — оба в своей PSR-записи.
        """
        meta = self._routing_meta_of(getattr(self._services, "name", None))
        if meta is None:
            return (None, None)
        inc = meta.get("routing_incarnation")
        epoch = meta.get("routing_epoch")
        return (
            int(inc) if isinstance(inc, int) else None,
            int(epoch) if isinstance(epoch, int) else None,
        )

    def _get_expected_incarnation(self, sender):
        """Известный получателю текущий incarnation отправителя (или ``None``).

        Читает ``PSR[sender].routing_incarnation`` — обновляется ``routing.refresh``
        при смене incarnation соседа. ``None`` (неизвестный процесс) → fail-open.
        """
        meta = self._routing_meta_of(sender)
        if meta is None:
            return None
        inc = meta.get("routing_incarnation")
        return int(inc) if isinstance(inc, int) else None

    def _register_message_guards(self) -> None:
        """Проводка receive/send-middleware процесса (Ф4.2): контракты + fencing.

        Оба живут в одном receive-pipeline (``_recv_mw.apply`` первым шагом
        ``receive()``), плюс fence добавляет send-mw для штампа. Порядок приёма:
        **fence-filter ПЕРВЫМ** (дроп стейл до валидации контракта), затем
        contract-check. Флаги:

          - ``FW_FENCE`` (дефолт **ON**; ``FW_FENCE=0`` → откат) — штамп+фильтр.
          - ``FW_CONTRACTS_STRICT`` (дефолт warn) — нарушение контракта дропает.

        Реестр контрактов создаётся пустым (ноль оверхеда) и вешается на процесс
        (``services.contract_registry``) — наполняется при регистрации обработчиков
        и отдаётся `introspect.capabilities` v1. Идемпотентно: если router уже нет
        (bare/тест без транспорта) — тихий no-op.
        """
        svc = self._services
        router = getattr(svc, "router_manager", None)
        if router is None:
            return

        # --- Реестр контрактов (пуст; наполнение — позже, декларативно) ---
        registry = getattr(svc, "contract_registry", None)
        if registry is None:
            from ...message_module import MessageContractRegistry

            registry = MessageContractRegistry()
            try:
                svc.contract_registry = registry
            except Exception:  # noqa: BLE001 — не все services допускают set-атрибут
                pass

        # Ф4.2 шаг 6: декларативное наполнение реестра контрактами параметров
        # built-in команд → introspect.capabilities отдаёт params_schema. Идемпотентно
        # (override=True): повторная проводка не падает на дубле.
        from .command_contracts import BUILTIN_COMMAND_CONTRACTS

        for _cmd, _schema in BUILTIN_COMMAND_CONTRACTS.items():
            try:
                # params_in_data=True: параметры команды едут в message["data"] —
                # warn-mw сверяет их, а не плоский конверт (H5, иначе инертна).
                registry.register(_cmd, _schema, params_in_data=True, override=True)
            except Exception:  # noqa: BLE001 — кривой контракт не должен ронять проводку
                pass

        inc_stat = getattr(router, "_inc_stat", None)

        from ...config_module.feature_flags import is_enabled

        # --- Fencing-token (FW_FENCE, дефолт ON) ---
        fence_on = is_enabled("FW_FENCE")
        if fence_on:
            from ...message_module import (
                make_fence_filter_middleware,
                make_fence_stamp_middleware,
            )

            sender_name = getattr(svc, "name", None) or "process"

            def _on_fence_drop(message, _inc=inc_stat, _svc=svc):
                if callable(_inc):
                    _inc("fence_dropped")
                log_warning = getattr(_svc, "_log_warning", None)
                if callable(log_warning):
                    fence = message.get("_fence") or {}
                    log_warning(
                        f"fence: отброшено от устаревшего инстанса {fence.get('sender')!r} "
                        f"inc={fence.get('inc')} (command={message.get('command')!r})",
                        module="lifecycle",
                    )

            router.add_send_middleware(make_fence_stamp_middleware(sender_name, self._get_own_fence))
            # fence-filter добавляем ПЕРВЫМ на receive (до contract-check).
            router.add_receive_middleware(
                make_fence_filter_middleware(self._get_expected_incarnation, on_drop=_on_fence_drop)
            )

        # --- Контракт-мидлвар (warn по умолчанию; strict за флагом) ---
        from ...message_module import make_contract_check_middleware

        strict = is_enabled("FW_CONTRACTS_STRICT")

        def _on_violation(check, _inc=inc_stat, _svc=svc, _strict=strict):
            if callable(_inc):
                _inc("contract_violations")
            log_warning = getattr(_svc, "_log_warning", None)
            if callable(log_warning):
                verb = "ДРОП (strict)" if _strict else "WARNING"
                log_warning(
                    f"contract {verb}: '{check.key}' — {check.diff_summary()}",
                    module="lifecycle",
                )

        router.add_receive_middleware(
            make_contract_check_middleware(registry, strict=strict, on_violation=_on_violation)
        )

        self._services._log_debug(
            f"Message guards зарегистрированы (fence={'on' if fence_on else 'off'}, "
            f"contracts={'strict' if strict else 'warn'})",
            module="lifecycle",
        )
