"""
Командный менеджер для обработки и управления командами.

Простая абстракция над диспетчером, упрощающая работу с командами.
Наследуется от BaseManager и использует ObservableMixin для единообразия со всеми менеджерами системы.
"""

from typing import Dict, Any, Callable, Optional, List, TYPE_CHECKING
import threading
import time

if TYPE_CHECKING:
    from multiprocessing import Process

    from ...worker_module.interfaces import IExecutorRegistry, OrderedExecutor

from ...dispatch_module import Dispatcher, DispatchStrategy
from ...base_manager import BaseManager, ObservableMixin

from ..interfaces import LOG_SOURCE, ICommandManager


class _Deferred:
    """Тип сентинела ``DEFERRED`` (Task 1.9a, ADR-CMD-006). Один экземпляр на процесс."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "DEFERRED"

    def __reduce__(self) -> str:
        # Копия/pickle возвращают тот же объект: проверка ``result is DEFERRED`` не ломается.
        return "DEFERRED"


#: Возврат ``handle_command(..., reply=r)`` для команды с исполнителем: ответ уйдёт через ``r``
#: ровно один раз (позже, с потока исполнителя, или уже ушёл на вызывающем). Без ``reply`` не
#: возвращается никогда — вызывающий без ``reply`` получает результат обработчика.
DEFERRED = _Deferred()

#: Допустимые значения ``targets`` в ``register_command``.
_TARGETS_ALLOWED = (None, "all")

#: Задача 1.7 (ADR-CMD-008): режим наблюдения вызова ещё не прочитан. Режим (``metadata["observe"]``
#: и ``metadata["observe_tag"]``) читается один раз на вызов ``handle_command`` — в первой фазе,
#: заставшей подписчиков; без подписчиков не читается вовсе.
_UNREAD = object()

#: Метрика сбоя наблюдателя команд: одна на каждый сбой, ``tags={"observer": имя}``.
_OBSERVER_ERRORS = "command_manager.observer.errors"

#: Имя, под которым учитывается сбой поиска режима наблюдения (поправка 24).
_PLAN_OBSERVER = "_plan"

#: F1c: код отказа «ждущая запись снята» (``KeyedExecutor.PREEMPTED``; литерал — без импорта worker_module).
_PREEMPTED = "preempted"

#: F1c: префикс имени служебной записи повтора СТОП (владелец 2026-12-01, вопрос 10: повторять каждую
#: разную стоп-команду): ``"stop:" + <имя команды>``.
_REPEAT_PREFIX = "stop:"

#: Метрика неуспешного исхода команды (её же пишет ``_finish_command``).
_EXECUTION_ERRORS = "command_manager.command.execution.errors"

#: F1c (ревью стадии 5): ключи повторов СТОП, исполняемых на ТЕКУЩЕМ потоке (стек, ``keys``). Стоп, вызванный из
#: самого повтора с пересекающимся ключом, нового повтора не ставит: ключ держит сам повтор, а иначе обработчик,
#: зовущий свой же стоп, ставил бы повторы бесконечно. Уровень модуля, а не менеджера: ``threading.local`` не пиклится.
_REPEAT_THREAD = threading.local()


def _running_repeat_keys() -> list[tuple[Any, frozenset[str]]]:
    """Стек ``(исполнитель, ключ)`` повторов СТОП, исполняемых на текущем потоке (создаётся при первом обращении)."""
    keys = getattr(_REPEAT_THREAD, "keys", None)
    if keys is None:
        keys = _REPEAT_THREAD.keys = []
    return keys


def _inside_repeat_of(executor: Any, key: frozenset[str] | None) -> bool:
    """Текущий поток исполняет повтор СТОП на ТОМ ЖЕ объекте исполнителя с ключом, пересекающимся с ``key``.

    Другой исполнитель с тем же ключом не в счёт: его операцию этот повтор не держит — свой повтор нужен.
    """
    if key is None:
        return False
    return any(
        entry_executor is executor and not key.isdisjoint(entry_key)
        for entry_executor, entry_key in getattr(_REPEAT_THREAD, "keys", ())
    )


class CommandManager(BaseManager, ObservableMixin, ICommandManager):
    """
    Командный менеджер для обработки и управления командами.

    Наследуется от BaseManager и использует ObservableMixin для:
    - Единообразия со всеми менеджерами системы
    - Автоматического логирования через ObservableMixin
    - Стандартного жизненного цикла (initialize/shutdown)

    Этот класс предоставляет простой интерфейс для регистрации и обработки команд,
    используя универсальный диспетчер для управления обработчиками.

    Attributes:
        manager_name (str): Имя менеджера (синоним process_name для совместимости)
        process_name (str): Имя процесса для идентификации (для обратной совместимости)
        dispatcher (Dispatcher): Внутренний диспетчер для управления обработчиками команд

    Пример использования:
        manager = CommandManager(
            manager_name="my_process",
            # Слот называется 'stats' — канон (CONNECTORS.md §1). Прежняя редакция
            # этой строки учила 'statistics': публичные прокси при нём создаются
            # (proxy_creator принимает оба имени), а встроенный self._record_metric
            # адресует ЖЁСТКО 'stats' — то есть метрики молча уходили в
            # manager_call_failures. Расхождение Н-6-сосед приёмки F1.
            managers={'logger': logger_manager, 'stats': stats_manager}
        )
        manager.initialize()

        manager.register_command("greet", greet_handler)
        result = manager.handle_command({"command": "greet", "data": {"name": "Alice"}})

        manager.shutdown()
    """

    def __init__(
        self,
        manager_name: str,
        process: Optional["Process"] = None,
        default_strategy: DispatchStrategy = DispatchStrategy.EXACT_MATCH,
        managers: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        config_manager: Optional[Any] = None,
        executors: "IExecutorRegistry | None" = None,
        **kwargs,
    ):
        """
        Инициализация командного менеджера.

        Args:
            manager_name (str): Имя менеджера (для BaseManager)
            process (Process): Ссылка на родительский процесс (опционально, для BaseManager)
            default_strategy (DispatchStrategy): Стратегия диспетчера по умолчанию
            managers: Словарь менеджеров {имя: менеджер} (logger, stats и т.д.)
            config: Конфигурация включения/выключения функций {имя: bool}
            config_manager: Менеджер конфигурации для динамического обновления
            executors: Task 1.9m — реестр исполнителей по имени (``IExecutorRegistry``): им разрешается
                строка в ``register_command(executor="<имя>")``. ``None`` — строковая форма отклоняется.
                Через ``managers=`` не передаётся: тот словарь уходит в реестр наблюдателей миксина.
            **kwargs: Дополнительные параметры для BaseManager и ObservableMixin
        """
        # Инициализация BaseManager
        BaseManager.__init__(self, manager_name=manager_name, process=process)

        # Для обратной совместимости
        self.process_name = manager_name

        mgr = managers or {}
        cfg = config or {}

        # Инициализация ObservableMixin
        ObservableMixin.__init__(
            self,
            managers=mgr,
            config=cfg,
        )

        self.dispatcher = Dispatcher(
            manager_name=f"{manager_name}_commands",
            process=process,
            default_strategy=default_strategy,
            managers=mgr,
            config=cfg,
        )

        # Гейт «рутинный успех команды» (observability.commands.log_success,
        # ЗАКРЫТ по умолчанию): успех штатной команды — не INFO-событие, на
        # hot-path это тысячи строк/сек (см. handle_command). Читаем из ТОГО
        # ЖЕ config-словаря, что enable_logging/enable_statistics выше —
        # один механизм переключения, не два (ADR-PM-018/ADR-CRM-006).
        self._log_success_enabled = bool(cfg.get("log_success", False))

        # Task 1.9a (ADR-CMD-006): реестр исполнителей команд — ВНЕ metadata
        # (get_handler_info отдаёт metadata по ссылке; объект исполнителя не должен
        # утекать в карточки и через границу процессов). Имя команды →
        # (исполнитель, key_from, targets). В metadata — только строки.
        self._executors: dict[str, tuple[OrderedExecutor, str | None, str | None]] = {}
        # F1c (ADR-CMD-009, правило П-СТОП): команды стоп-класса. Имя команды → (исполнитель, чьи ждущие
        # снимаются; его имя в реестре; key_from; targets). Отдельно от ``_executors``: у стоп-команды
        # варианта ``key_from`` своего исполнителя нет. Объект исполнителя в metadata не кладётся.
        self._preempts: dict[str, tuple[Any, str, str | None, str | None]] = {}
        # F1g: номер приёма стоп-класса и последний стоп каждого (исполнитель, ключ). Под одним замком,
        # чтобы общая команда и стоп имели одну последовательность даже при разных вызывающих потоках.
        self._preempt_lock = threading.Lock()
        self._preempt_accept = 0
        self._last_keyed_stop: dict[tuple[str, str], int] = {}
        # Task 1.9m (ADR-CMD-007): источник исполнителей по имени (строка в ``executor=``).
        self._executor_source = executors
        # Имена команд, о внеочередном исполнении которых (вызов без reply) уже
        # сказан WARNING: один на имя за жизнь менеджера.
        self._out_of_queue_warned: set[str] = set()

        # Задача 1.7 (ADR-CMD-008): наблюдатели команд. Набор — неизменяемый кортеж пар
        # (имя, callback), заменяется целиком под замком (копия при записи); путь команды
        # замок не берёт и обходит снимок. ``_live_observers`` — тот же кортеж при включённом
        # выключателе и ``()`` при выключенном: путь команды делает одну проверку на фазу.
        self._observers_lock = threading.Lock()
        self._observers: tuple[tuple[str, Callable[[str, dict], None]], ...] = ()
        self._observers_enabled = True
        self._live_observers: tuple[tuple[str, Callable[[str, dict], None]], ...] = ()
        # Имена наблюдателей, о сбое которых уже сказан WARNING: один на имя за жизнь менеджера.
        # dict, а не set: ``setdefault`` — атомарная проверка-и-запись без замка на пути команды.
        self._observer_warned: dict[str, object] = {}

        # НЕ вызываем initialize() здесь - это делается явно после создания

    # ========================================================================
    # РЕАЛИЗАЦИЯ BaseManager - ЖИЗНЕННЫЙ ЦИКЛ
    # ========================================================================

    def initialize(self) -> bool:
        """
        Инициализация командного менеджера.

        Инициализирует внутренний диспетчер и готовит менеджер к работе.

        Returns:
            bool: True если инициализация успешна
        """
        try:
            # Инициализация диспетчера
            if not self.dispatcher.initialize():
                return False

            self.is_initialized = True
            self._log_info(f"CommandManager '{self.manager_name}' initialized")
            self._record_metric("command_manager.initialization.success", tags={"name": self.manager_name})
            return True
        except Exception as e:
            # Task 1.3b: было `_log_error` + `_track_error("...", error=e)` — второй
            # вызов передавал `error` и позиционно, и по имени (TypeError внутри
            # except). Один коннектор — `report_error` — не ловит и не может
            # поймать это же несоответствие сигнатуры.
            self.report_error(e, context="command_manager.initialize", name=self.manager_name)
            return False

    def _on_shutdown(self) -> bool:
        """
        Завершение работы командного менеджера.

        Завершает внутренний диспетчер и освобождает ресурсы.

        Returns:
            bool: True если завершение успешно
        """
        try:
            # Завершение диспетчера
            if self.dispatcher:
                self.dispatcher.shutdown()

            self.is_initialized = False
            self._log_info(f"CommandManager '{self.manager_name}' shutdown completed")
            self._record_metric("command_manager.shutdown.success", tags={"name": self.manager_name})
            return True
        except Exception as e:
            self.report_error(e, context="command_manager.shutdown", name=self.manager_name)
            return False

    # ========================================================================
    # РЕАЛИЗАЦИЯ BaseCommandManager - РАБОТА С КОМАНДАМИ
    # ========================================================================

    def register_command(
        self,
        command_name: str,
        handler: Callable,
        expects_full_message: bool = False,
        metadata: Dict[str, Any] = None,
        efficiency: int = 0,
        tags: List[str] = None,
        strategy: Optional[DispatchStrategy] = None,
        executor: "OrderedExecutor | str | None" = None,
        key_from: str | None = None,
        targets: str | None = None,
        preempts: str | None = None,
        **kwargs,
    ) -> bool:
        """
        Регистрация новой команды.

        Args:
            command_name (str): Название команды (ключ для диспетчеризации)
            handler (Callable): Функция-обработчик команды
            expects_full_message (bool): Если True, обработчик получает всё сообщение
            metadata (Dict): Дополнительные метаданные команды
            efficiency (int): Уровень эффективности (для FALLBACK_MATCH)
            tags (List[str]): Список тегов для группировки
            strategy (DispatchStrategy): Стратегия для регистрации (опционально)
            executor: Task 1.9a — исполнитель с порядком по ключу (``OrderedExecutor``).
                ``None`` (умолчание) — команда синхронная, как всегда. С исполнителем команда,
                пришедшая с ``reply``, исполняется на потоке исполнителя (ADR-CMD-006). Строка — имя
                исполнителя в реестре ``executors`` (Task 1.9m): разрешается при регистрации, неизвестное
                имя, пустое имя или отсутствие реестра — отказ (``False`` + WARNING).
            key_from: имя поля ``data``, из которого берётся ключ: ``frozenset({data[key_from]})``.
            targets: ``"all"`` — ключ ``None`` («все ключи»). С ``executor`` задаётся ровно
                один из ``key_from`` / ``targets``.
            preempts: F1c (ADR-CMD-009, правило П-СТОП) — команда стоп-класса: имя исполнителя в реестре
                ``executors`` (разрешается при регистрации), чьи ЖДУЩИЕ операции снимаются до обработчика.
                Ровно два сочетания: ``preempts`` + ``key_from`` без своего ``executor`` («вне очереди»,
                поток приёма; после обработчика — повтор на исполнителе, если ключ был занят) или
                ``preempts`` + ``targets="all"``, свой ``executor`` по желанию (повтора нет). Успех кладёт
                ``metadata["preempts"] = <имя>``; ``preempts`` из ``metadata`` вызывающего убирается всегда.
            **kwargs: Дополнительные аргументы для регистрации обработчика

        Returns:
            bool: Успешность регистрации. ``False`` + WARNING без регистрации, если: ``executor``
            задан не ровно с одним из ``key_from`` / ``targets="all"``; ``targets`` вне
            ``{None, "all"}``; ``key_from`` / ``targets`` без ``executor`` (кроме команд с ``preempts``);
            ``executor`` при ``metadata["manages_own_reply"]`` (отказы исполнителя ушли бы в no-op ``reply``).
            С ``preempts`` ещё (значения аргументов в текст не идут): ``preempts`` не непустая ``str``; нет
            реестра или имени в нём; у найденного нет вызываемого ``cancel_pending``; нет ни ``key_from``, ни
            ``targets`` или заданы оба; ``key_from`` вместе с ``executor``; ``executor`` — тот же объект;
            ``key_from`` вместе с ``metadata["manages_own_reply"]`` (повтор ответил бы на тот же запрос второй раз).

        Example:
            def greet_handler(data):
                return f"Hello, {data.get('name', 'World')}!"

            manager.register_command("greet", greet_handler)
        """
        self._log_debug(f"Registering command: {command_name}", module=LOG_SOURCE)
        self._record_metric("command_manager.command.registration.attempts", tags={"command": command_name})

        executor_name: str | None = None
        refusal: str | None = None
        if isinstance(executor, str):
            executor_name = executor
            executor, refusal = self._resolve_executor_name(executor_name)
        preempt_target: Any = None
        if refusal is None and preempts is not None:
            preempt_target, refusal = self._preempt_refusal(preempts, executor, key_from, targets, metadata)
        if refusal is None:
            refusal = self._executor_refusal(executor, key_from, targets, metadata, preempting=preempts is not None)
        if refusal is not None:
            self._log_warning(
                f"Command '{command_name}' не зарегистрирована: {refusal}",
                module=LOG_SOURCE,
            )
            self._record_metric("command_manager.command.registration.failed", tags={"command": command_name})
            return False
        metadata = self._without_preempts_key(metadata)
        if preempt_target is not None:
            # F1c Д6: имя исполнителя, чьи ждущие снимаются (по нему хаб проверяет защиту СТОП). Ключи
            # ``executor`` / ``key_from`` для команды без своего исполнителя НЕ ставятся: по ``executor``
            # роутер решает, передавать ли ``reply``.
            metadata = dict(metadata or {})
            metadata["preempts"] = preempts
        if executor is not None:
            # Только строки: metadata отдаётся наружу по ссылке (get_handler_info,
            # introspect). Словарь вызывающего не мутируем — копия.
            metadata = dict(metadata or {})
            metadata["executor"] = executor_name or str(getattr(executor, "name", None) or type(executor).__name__)
            if key_from is not None:
                metadata["key_from"] = key_from
            if targets is not None:
                metadata["targets"] = targets

        result = self.dispatcher.register_handler(
            key=command_name,
            handler=handler,
            expects_full_message=expects_full_message,
            metadata=metadata,
            efficiency=efficiency,
            tags=tags,
            strategy=strategy,
        )

        if result:
            if executor is not None:
                self._executors[command_name] = (executor, key_from, targets)
            if preempt_target is not None:
                self._preempts[command_name] = (preempt_target, preempts, key_from, targets)
            self._log_debug(lambda: f"Command '{command_name}' registered successfully", module=LOG_SOURCE)
            self._record_metric("command_manager.command.registration.success", tags={"command": command_name})
        else:
            self._log_warning(f"Failed to register command '{command_name}'", module=LOG_SOURCE)
            self._record_metric("command_manager.command.registration.failed", tags={"command": command_name})

        return result

    def _resolve_executor_name(self, name: str) -> "tuple[OrderedExecutor | None, str | None]":
        """Разрешить имя исполнителя через реестр (Task 1.9m): ``(объект, None)`` или ``(None, причина отказа)``."""
        if not name:
            return None, "пустое имя исполнителя"
        if self._executor_source is None:
            return None, f"исполнитель по имени '{name}' без менеджера исполнителей"
        found = self._executor_source.get(name)
        if found is None:
            return None, f"исполнитель '{name}' не найден"
        return found, None

    @staticmethod
    def _executor_refusal(
        executor: "OrderedExecutor | None",
        key_from: str | None,
        targets: str | None,
        metadata: Dict[str, Any] | None,
        *,
        preempting: bool = False,
    ) -> str | None:
        """Причина отказа регистрации по аргументам Task 1.9a или ``None``, если сочетание допустимо.

        ``preempting`` (F1c): у команды с ``preempts`` правило «``key_from``/``targets`` без ``executor``» снято
        (сочетания проверил ``_preempt_refusal``).
        """
        if targets not in _TARGETS_ALLOWED:
            return f"targets={targets!r} вне {{None, 'all'}}"
        if executor is None:
            if not preempting and (key_from is not None or targets is not None):
                return "key_from/targets без executor"
            return None
        if not callable(getattr(executor, "submit", None)):
            return "executor без метода submit (ожидается OrderedExecutor)"
        if (key_from is None) == (targets is None):
            return "executor требует ровно одно из key_from / targets='all'"
        if key_from is not None and not (isinstance(key_from, str) and key_from):
            return "key_from должен быть непустой строкой"
        if (metadata or {}).get("manages_own_reply"):
            return "executor несовместим с metadata.manages_own_reply (отказы исполнителя ушли бы в no-op reply)"
        return None

    def _preempt_refusal(
        self,
        preempts: Any,
        executor: "OrderedExecutor | None",
        key_from: Any,
        targets: Any,
        metadata: Any,
    ) -> tuple[Any, str | None]:
        """F1c Д1: ``(исполнитель, чьи ждущие снимаются; None)`` или ``(None, причина отказа)``.

        Значения негодных аргументов (имя, ``key_from``, ``targets``) в текст причины не идут.
        """
        if not (isinstance(preempts, str) and preempts):
            return None, "preempts должен быть непустой строкой (имя исполнителя)"
        if self._executor_source is None:
            return None, "preempts без менеджера исполнителей"
        found = self._executor_source.get(preempts)
        if found is None:
            return None, "исполнитель из preempts не найден в реестре"
        if not callable(getattr(found, "cancel_pending", None)):
            return None, "у исполнителя из preempts нет cancel_pending — снимать ждущие нечем"
        if (key_from is None) == (targets is None):
            return None, "preempts требует ровно одно из key_from / targets='all'"
        if targets is not None and targets != "all":
            return None, "preempts: targets допускает только 'all'"
        if key_from is not None and not (isinstance(key_from, str) and key_from):
            return None, "key_from должен быть непустой строкой"
        if key_from is not None and executor is not None:
            return None, "preempts с key_from исполняется вне очереди — свой executor не допускается"
        if key_from is not None and (metadata or {}).get("manages_own_reply"):
            # Ревью стадии 5: обработчик, отвечающий сам, на повторе ответил бы на тот же запрос второй раз.
            return None, "preempts с key_from несовместим с metadata.manages_own_reply (повтор ответил бы второй раз)"
        if executor is not None and executor is found:
            return None, "executor — тот же исполнитель, что и preempts"
        return found, None

    @staticmethod
    def _without_preempts_key(metadata: Any) -> Any:
        """F1c Д6: ключ ``preempts`` из ``metadata`` вызывающего убирается (копия; без ключа — тот же объект)."""
        if isinstance(metadata, dict) and "preempts" in metadata:
            return {key: value for key, value in metadata.items() if key != "preempts"}
        return metadata

    def _preempt_binding(self, command_name: Any) -> tuple[Any, str, str | None, str | None] | None:
        """Привязка стоп-класса команды или ``None`` (нехешируемое имя — ``None``, как «нет привязки»)."""
        try:
            return self._preempts.get(command_name)
        except TypeError:
            return None

    def log_registration_summary(self) -> None:
        """
        INFO-сводка регистрации — ОДНА строка, снимок таблицы команд НА
        МОМЕНТ ВЫЗОВА, а не «итог бута»: следующий ``register_command()``
        делает эту сводку устаревшей, и это ожидаемо — метод не хранит
        прошлое значение, каждый вызов считает таблицу заново.

        Прод зовёт этот метод РОВНО ОДИН РАЗ за ВОПЛОЩЕНИЕ процесса:
        ``ProcessModule.run()``,
        сразу после последней бутовой регистрации (``BuiltinCommands.register()``).
        Слово «воплощение», а не «процесс», выбрано по находке ревью Task 3.2:
        ``ProcessManagerProcess.restart_process`` поднимает НОВЫЙ OS-процесс, у
        которого свой ``run()``, — значит в каталоге одного логического процесса
        после авто-рестарта окажутся ДВЕ сводки, по одной на воплощение, и это
        правильно. Формулировка «за процесс» отправила бы читателя искать дефект.

        «Ровно один раз» — свойство ТОЙ точки вызова, а не этого метода:
        флага «уже вызывалась» здесь нарочно нет (Task 3.2, К2).

        Вложенный диспетчер этого менеджера (``self.dispatcher``) СВОЙ
        ``log_registration_summary()`` из ``run()`` не получает — вердикт
        CTO: ``register_command`` делегирует РОВНО в один вызов
        ``self.dispatcher.register_handler``, поэтому счётчики обоих
        менеджеров равны по построению (стенд Task 3.2: 71/71, 93/93 на всех
        восьми процессах прототипа). Две INFO-строки с одним и тем же числом
        под разными существительными были бы загадкой для читателя лога, а
        не информацией — см. докстринг ``Dispatcher.log_registration_summary``
        за симметричным объяснением с той стороны.

        Поздняя регистрация (горячая пересборка) сводкой не покрывается —
        о ней по-прежнему говорит построчный DEBUG у ``register_command()``.
        Механизм, который приносит пачку регистраций, обязан сам сказать
        «+N/-M» (только он знает границы своей пачки) и вправе позвать эту
        сводку после неё — в Task 3.2 это не делается.
        """
        count = len(self.get_commands())
        self._log_info(
            f"CommandManager '{self.manager_name}' registration summary: {count} commands",
            module=LOG_SOURCE,
        )

    def stopped_after(self, message: Dict, executor_name: str, key: str) -> bool:
        """Был ли стоп ``(executor_name, key)`` принят позже общей команды ``message``.

        Вызывается обработчиком общей команды с ``preempts`` и ``targets="all"``. Номер приёма ставит
        :meth:`_handle_preempting` в копию сообщения; вход вызывающего не меняется. Неверный или отсутствующий
        номер — ``ValueError``: такой обработчик не вправе молча решить, что стопа не было.
        """
        accept = message.get("_preempt_accept") if isinstance(message, dict) else None
        if type(accept) is not int or accept < 0:
            raise ValueError("stopped_after: нужен целый неотрицательный _preempt_accept")
        with self._preempt_lock:
            last_stop = self._last_keyed_stop.get((executor_name, key), 0)
        return last_stop > accept

    def _accept_preempt(self, executor_name: str, key: str | None) -> int:
        """Выдать номер приёма; для стопа ключа атомарно записать его до снятия и обработчика."""
        with self._preempt_lock:
            self._preempt_accept += 1
            accept = self._preempt_accept
            if key is not None:
                self._last_keyed_stop[(executor_name, key)] = accept
            return accept

    def handle_command(self, message: Dict, *, reply: Callable[[Any], None] | None = None) -> Any:
        """
        Обработка командного сообщения.

        Args:
            message (Dict): Сообщение для обработки. Ожидается поле 'command' с именем команды.
            reply: Task 1.9a — приёмник результата для команды с исполнителем (ADR-CMD-006).
                Команда без исполнителя исполняется синхронно, ``reply`` не используется.

        Returns:
            Any: Результат выполнения команды или ``{"status": "error", "reason": "..."}``
            (ошибки обрабатываются внутри ``Dispatcher.dispatch()``).

            Команда с исполнителем:
            - ключ не извлечён (``data[key_from]`` нет / не непустая ``str``) → возврат
              ``{"success": False, "error": "key_missing", "command": <имя>}`` + WARNING, обработчик не
              вызван, ``reply`` не вызван (и с ``reply``, и без);
            - с ``reply`` → операция отдана исполнителю, возврат ``DEFERRED``; ``reply`` получит
              результат ровно один раз (или отказ исполнителя ``system_stopping`` / ``executor_busy``);
            - без ``reply`` → исполнение на месте + один WARNING на имя «исполнено вне очереди ключа»;
              без ``reply`` ``DEFERRED`` не возвращается никогда.

            Команда с ``preempts`` (F1c, ADR-CMD-009): сначала, на этом потоке, снимаются ждущие операции
            исполнителя ``preempts`` по ключу; затем обработчик тем же путём и с тем же ответом, что без
            ``preempts``; при ``key_from`` и занятом ключе — повтор служебной записью исполнителя (в ``finally``).

        Example:
            message = {
                "command": "greet",
                "data": {"name": "Alice"}
            }
            result = manager.handle_command(message)
        """
        command_name = message.get("command", "unknown")

        self._log_debug(f"Handling command: {command_name}", module=LOG_SOURCE, command=command_name)
        self._record_metric("command_manager.command.execution.attempts", tags={"command": command_name})

        preempt = self._preempt_binding(command_name) if self._preempts else None
        if preempt is not None:
            return self._handle_preempting(message, command_name, reply, preempt)
        return self._dispatch_command(message, command_name, reply)

    # ========================================================================
    # СТОП-КЛАСС (F1c, ADR-CMD-009, правило П-СТОП)
    # ========================================================================

    def _handle_preempting(
        self,
        message: Dict,
        command_name: str,
        reply: Callable[[Any], None] | None,
        binding: tuple[Any, str, str | None, str | None],
    ) -> Any:
        """П-СТОП п.6: снять ждущие ключа → обработчик → повтор, если ключ был занят (F1c Д2).

        Снятие — на этом потоке, до любой подачи, и с ``reply``, и без. Обработчик — ``_dispatch_command``,
        как у команды без ``preempts``. Повтор — только при ``key_from``, в ``finally``: и при ответе-ошибке,
        и при исключении обработчика.
        """
        executor, executor_name, key_from, _targets = binding
        key: frozenset[str] | None = None
        snapshot: Dict = message
        if key_from is not None:
            data = message.get("data")
            value = data.get(key_from) if isinstance(data, dict) else None
            if not (isinstance(value, str) and value):
                # Д2(г): без годного ключа — ни снятия, ни повтора; обработчик как без preempts. Значение
                # поля в текст не попадает (может быть чем угодно).
                self._log_warning(
                    f"Command '{command_name}': поле ключа '{key_from}' отсутствует или не непустая строка — "
                    f"ждущие исполнителя '{executor_name}' не сняты, повтора нет",
                    module=LOG_SOURCE,
                )
                return self._dispatch_command(message, command_name, reply)
            key = frozenset({value})
            # Д2(в): снимок ДО первого обработчика — он вправе менять ``message`` и ``data``.
            snapshot = dict(message)
            if isinstance(data, dict):
                snapshot["data"] = dict(data)
            # F1g: запись стопа предшествует и снятию, и обработчику; повтор использует прежний snapshot и
            # проходит мимо _handle_preempting, поэтому нового номера не создаёт.
            self._accept_preempt(executor_name, value)
        else:
            # Общая команда получает номер в своей копии верхнего уровня; вход вызывающего и data не меняются.
            snapshot = dict(message)
            snapshot["_preempt_accept"] = self._accept_preempt(executor_name, None)

        raised: BaseException | None = None
        try:
            busy = bool(executor.cancel_pending(key)[1])
        except Exception as exc:  # noqa: BLE001 — Д2(д): лишний стоп безопаснее пропущенного
            busy = True
            self._log_error(
                f"Command '{command_name}': снятие ждущих '{executor_name}' бросило {type(exc).__name__} — "
                f"ключ считается занятым",
                module=LOG_SOURCE,
            )
        except BaseException as exc:  # noqa: BLE001 — пробрасывается после обработчика и повтора
            busy = True
            raised = exc

        try:
            result = self._dispatch_command(snapshot if key_from is None else message, command_name, reply)
        finally:
            # Стоп из самого повтора того же ключа повтора не ставит (ревью стадии 5): ключ держит этот повтор.
            if key_from is not None and busy and not _inside_repeat_of(executor, key):
                self._submit_preempt_repeat(executor, key, command_name, snapshot)
        if raised is not None:
            raise raised
        return result

    def _submit_preempt_repeat(
        self, executor: Any, key: frozenset[str] | None, command_name: str, snapshot: Dict
    ) -> None:
        """Поставить повтор СТОП служебной записью ``"stop:" + <имя>`` (F1c Д2(в), Д3).

        Ответ повтора отправителю не идёт никогда. Заменён более поздним повтором (``preempted``) — молча;
        прочий отказ — один WARNING, метрика ошибок, фаза ``refused`` с ``preempt_repeat=True``.
        """
        ran = [False]

        def repeat() -> Any:
            ran[0] = True
            running = _running_repeat_keys()
            # Метка потока: стоп того же исполнителя и ключа изнутри этого повтора нового повтора не ставит.
            running.append((executor, key))
            try:
                return self._run_preempt_repeat(command_name, snapshot)
            except BaseException as exc:  # noqa: BLE001 — сбой вне обработчика (наблюдатель, логгер)
                # BaseException на рабочем общего исполнителя закрыл бы очередь ВСЕХ приборов.
                self._log_error(
                    f"Command '{command_name}': повтор СТОП прерван {type(exc).__name__} — исполнитель живёт",
                    module=LOG_SOURCE,
                )
                return {"status": "error", "reason": type(exc).__name__}
            finally:
                running.pop()

        def repeat_reply(answer: Any) -> None:
            if ran[0]:
                return  # исход уже учтён действием повтора
            error = answer.get("error") if isinstance(answer, dict) else None
            if error == _PREEMPTED:
                return  # заменён более поздним повтором того же имени и ключа — молча (Д3)
            code = error if isinstance(error, str) and error else "unknown"
            self._log_warning(f"Command '{command_name}': повтор СТОП не исполнен — {code}", module=LOG_SOURCE)
            self._record_metric(_EXECUTION_ERRORS, tags={"command": command_name})
            if observers := self._live_observers:
                self._notify(
                    observers, "refused", _UNREAD, command_name, snapshot, refused_by=code, preempt_repeat=True
                )

        repeat.__name__ = command_name
        try:
            executor.submit(repeat, key, repeat_reply, sticky=_REPEAT_PREFIX + command_name)
        except Exception as exc:  # noqa: BLE001 — сбой подачи не меняет ответ СТОП
            self._log_error(
                f"Command '{command_name}': повтор СТОП не поставлен — {type(exc).__name__}", module=LOG_SOURCE
            )

    def _run_preempt_repeat(self, command_name: str, snapshot: Dict) -> Any:
        """Исполнение повтора на рабочем исполнителя: как обычная команда, фазы с ``preempt_repeat=True``.

        ``BaseException`` обработчика ловится: одна ERROR, исход — как неуспешный ответ.
        """
        plan = _UNREAD
        if observers := self._live_observers:
            plan = self._notify(observers, "received", plan, command_name, snapshot, preempt_repeat=True)
        broke: str | None = None
        t0 = time.perf_counter()
        try:
            res = self.dispatcher.dispatch(snapshot, key_field="command", data_field="data")
        except Exception as exc:  # noqa: BLE001 — тот же конверт, что у действия исполнителя
            res = {"status": "error", "reason": str(exc)}
        except BaseException as exc:  # noqa: BLE001 — Д2(в): не закрывать общий исполнитель
            broke = type(exc).__name__
            res = {"status": "error", "reason": broke}
        duration = time.perf_counter() - t0
        if broke is not None:
            self._log_error(
                f"Command '{command_name}': обработчик повтора СТОП бросил {broke} — исполнитель живёт",
                module=LOG_SOURCE,
            )
        ok = self._finish_command(command_name, res, duration)
        if observers := self._live_observers:
            self._notify(
                observers,
                "finished",
                plan,
                command_name,
                snapshot,
                result=res,
                ok=ok,
                dur_ms=duration * 1000.0,
                preempt_repeat=True,
            )
        return res

    def _dispatch_command(self, message: Dict, command_name: Any, reply: Callable[[Any], None] | None) -> Any:
        """Путь команды без ``preempts`` (и обработчик стоп-команды): исполнитель или синхронно."""
        binding = self._executors.get(command_name) if self._executors else None
        if binding is not None:
            executor, key_from, _targets = binding
            if key_from is None:
                key = None  # targets="all": «все ключи»
            else:
                data = message.get("data")
                value = data.get(key_from) if isinstance(data, dict) else None
                if not (isinstance(value, str) and value):
                    # Значение поля в текст не попадает (может быть чем угодно).
                    self._log_warning(
                        f"Command '{command_name}': поле ключа '{key_from}' отсутствует или не непустая строка — "
                        f"отказ key_missing, обработчик не вызван",
                        module=LOG_SOURCE,
                    )
                    self._record_metric("command_manager.command.execution.errors", tags={"command": command_name})
                    if observers := self._live_observers:
                        self._notify(observers, "refused", _UNREAD, command_name, message, refused_by="key_missing")
                    return {"success": False, "error": "key_missing", "command": command_name}
                key = frozenset({value})

            if reply is not None:
                ran = [False]  # action стартовала → ответ её; иначе ответ — отказ исполнителя

                def action() -> Any:
                    # Блок после диспетчеризации (лог, метрики, длительность) — ПОСЛЕ
                    # исполнения, на потоке исполнителя: метрика меряет исполнение, не подачу.
                    ran[0] = True
                    plan = _UNREAD
                    if observers := self._live_observers:
                        plan = self._notify(observers, "received", plan, command_name, message)
                    t0 = time.perf_counter()
                    try:
                        res = self.dispatcher.dispatch(message, key_field="command", data_field="data")
                    except Exception as exc:  # noqa: BLE001 — тот же конверт, что у роутера
                        res = {"status": "error", "reason": str(exc)}
                    duration = time.perf_counter() - t0
                    ok = self._finish_command(command_name, res, duration)
                    if observers := self._live_observers:
                        self._notify(
                            observers,
                            "finished",
                            plan,
                            command_name,
                            message,
                            result=res,
                            ok=ok,
                            dur_ms=duration * 1000.0,
                        )
                    return res

                def counted_reply(r: Any) -> None:
                    # Отказ исполнителя (system_stopping / executor_busy) без исполнения action —
                    # тоже исход команды: ошибка в логе и метрике errors, без длительности
                    # (исполнения не было). Ревью р.1 п.3.
                    # reply — в finally: сбой учёта исхода не должен отнять у инициатора ответ
                    # (ревью р.2, мелочь Б).
                    try:
                        if not ran[0]:
                            error = r.get("error") if isinstance(r, dict) else r
                            self._finish_command(command_name, {"status": "error", "reason": error}, None)
                            if observers := self._live_observers:
                                # Произвольный объект ответа строкой в ctx не переводится (поправка 17).
                                code = error if isinstance(r, dict) and isinstance(error, str) and error else "unknown"
                                self._notify(observers, "refused", _UNREAD, command_name, message, refused_by=code)
                    finally:
                        reply(r)

                action.__name__ = command_name
                executor.submit(action, key, counted_reply)
                return DEFERRED

            if command_name not in self._out_of_queue_warned:
                self._out_of_queue_warned.add(command_name)
                self._log_warning(
                    f"Command '{command_name}' вызвана без reply — исполнено вне очереди ключа "
                    f"(на вызывающем потоке, мимо исполнителя); следующий такой вызов — без WARNING",
                    module=LOG_SOURCE,
                )

        plan = _UNREAD
        if observers := self._live_observers:
            plan = self._notify(observers, "received", plan, command_name, message)
        # 2.2 (Р2.2-10): часы длительности — ``perf_counter``, а не ``time``.
        # Одна команда на этом пути живёт десятки-сотни микросекунд, а шаг
        # ``time.time()``/``monotonic`` на Windows ≈ 15.6 мс: все замеры короче
        # шага давали ровно 0.0 либо ровно 0.0156, то есть по бакетам
        # длительностей раскладывались бы двумя столбиками вместо распределения.
        # Значение используется ТОЛЬКО как разность — эпоха ``perf_counter``
        # (произвольная точка отсчёта) роли не играет.
        # Задача 1.7: отсчёт — сразу перед ``dispatch``, как у пути с исполнителем: время фазы
        # ``received`` и подачи в метрику исполнения не входит, ``dur_ms`` — только ``dispatch``.
        start_time = time.perf_counter()
        try:
            result = self.dispatcher.dispatch(message, key_field="command", data_field="data")
        except BaseException:
            # Исключение (и BaseException: SystemExit из обработчика) идёт дальше, как до 1.7;
            # наблюдатель получает исход без ответа.
            if observers := self._live_observers:
                dur_ms = (time.perf_counter() - start_time) * 1000.0
                self._notify(observers, "finished", plan, command_name, message, dur_ms=dur_ms)
            raise
        duration = time.perf_counter() - start_time
        ok = self._finish_command(command_name, result, duration)
        if observers := self._live_observers:
            if not ok and self._is_unknown(command_name, result):
                # Задача 1.3f: обработчика нет — только ``refused``; ``("", "")`` — режим по умолчанию и пустой тег.
                self._notify(observers, "refused", ("", ""), command_name, message, refused_by="unknown_command")
            else:
                self._notify(
                    observers, "finished", plan, command_name, message, result=result, ok=ok, dur_ms=duration * 1000.0
                )
        return result

    def _is_unknown(self, command_name: Any, result: Any) -> bool:
        """Команда без обработчика (задача 1.3f): непустое имя, текст «No handler» и обработчика по имени нет.

        Сначала текст, потом поиск: успех и обычная ошибка лишнего поиска не делают. Одного текста мало (чужая
        ``strategy``, обработчик вернул тот же текст), одного поиска тоже. Сбой поиска — «не знаем» (``False``),
        ответ команды не меняется. ``reason`` чужой: не ``str`` не сравнивается вовсе, подкласс ``str``
        сравнивается ``str.__eq__`` — чужой ``__eq__`` не должен менять ответ только из-за наблюдателя.
        """
        if not (isinstance(command_name, str) and command_name):
            return False
        reason = result.get("reason") if isinstance(result, dict) else None
        if not (isinstance(reason, str) and str.__eq__(reason, f"No handler for key '{command_name}'")):
            return False
        try:
            return self.dispatcher.get_handler_info(command_name) is None
        except Exception:  # noqa: BLE001 — ответ команды уже есть, сбой поиска его не меняет
            return False

    def _finish_command(self, command_name: str, result: Any, duration: float | None) -> bool:
        """Блок после диспетчеризации: лог ошибки/успеха, метрики, длительность исполнения.

        ``duration=None`` — исполнения не было (отказ исполнителя): длительность не пишется.

        Задача 1.7: ошибка — ``dict`` с ``status == "error"`` или ``success is False``. Текст WARNING
        одним правилом: первое непустое из ``reason``, ``error``, ``message``, иначе ``no reason``.

        Returns:
            bool: ``True`` — исход успешный (это ``ok`` фазы ``finished``), ``False`` — ошибка.
        """
        if isinstance(result, dict) and (result.get("status") == "error" or result.get("success") is False):
            reason = result.get("reason") or result.get("error") or result.get("message") or "no reason"
            self._log_warning(f"Command '{command_name}' failed: {reason}", module=LOG_SOURCE)
            self._record_metric("command_manager.command.execution.errors", tags={"command": command_name})
            ok = False
        else:
            # Рутинный успех — не INFO-событие: на hot-path (тысячи команд/сек,
            # напр. state.merge) именно эта строка топила ротацию логов
            # (messages.log вырос до 645 МБ за один прогон). Гейт у ИСТОЧНИКА:
            # f-string форматируется, только если log_success явно включён
            # (observability.commands.log_success) — по умолчанию запись не
            # производится вовсе, а не просто фильтруется на выходе.
            if self._log_success_enabled:
                self._log_info(
                    f"Command '{command_name}' executed successfully in {duration:.3f}s",
                    module=LOG_SOURCE,
                )
            self._record_metric("command_manager.command.execution.success", tags={"command": command_name})
            ok = True

        if duration is not None:
            self._record_timing("command_manager.command.execution.duration", duration, tags={"command": command_name})
        return ok

    def set_log_success_enabled(self, enabled: bool) -> None:
        """Включить/выключить лог рутинного успеха команд (observability control plane).

        Дефолт — выключено (см. ``__init__``: ``cfg.get("log_success", False)``):
        успешное выполнение штатной команды — не INFO-событие, на hot-path это
        тысячи строк/сек. Ошибки/неуспех эта настройка не трогает — handle_command
        логирует их всегда, независимо от значения этого флага.
        """
        self._log_success_enabled = bool(enabled)

    # ========================================================================
    # НАБЛЮДАТЕЛИ КОМАНД (задача 1.7, ADR-CMD-008)
    # ========================================================================

    def add_observer(self, name: str, callback: Callable[[str, dict], None], /) -> None:
        """Подписать наблюдателя команд под именем ``name``.

        То же имя заменяет прежнего подписчика и сохраняет его место в порядке вызова.
        Набор заменяется целиком под замком: идущий обход видит прежний снимок.
        Вызов из callback разрешён.

        Args:
            name: Имя подписчика (ключ замены и тег метрики сбоя).
            callback: ``callback(phase, ctx)``; фазы и ключи ``ctx`` — в README, раздел «Наблюдатели».
        """
        with self._observers_lock:
            entries = list(self._observers)
            for index, (current, _old) in enumerate(entries):
                if current == name:
                    entries[index] = (name, callback)
                    break
            else:
                entries.append((name, callback))
            self._publish_observers(tuple(entries))

    def remove_observer(self, name: str, /) -> bool:
        """Снять наблюдателя по имени.

        Идущих вызовов не ждёт: callback может прийти и после возврата. Вызов из callback разрешён.

        Args:
            name: Имя подписчика.

        Returns:
            bool: ``True`` — подписчик был и снят; ``False`` — такого имени нет.
        """
        with self._observers_lock:
            entries = tuple(entry for entry in self._observers if entry[0] != name)
            if len(entries) == len(self._observers):
                return False
            self._publish_observers(entries)
            return True

    def set_observers_enabled(self, enabled: bool, /) -> None:
        """Включить или выключить вызовы всех наблюдателей (умолчание — включено).

        Выключатель берётся на каждую фазу: выключение из callback фазы ``received``
        снимает ``finished`` той же команды. Подписки не теряются.

        Args:
            enabled: ``True`` — наблюдатели зовутся; ``False`` — ни одного вызова, ``ctx`` не собирается.
        """
        with self._observers_lock:
            self._observers_enabled = bool(enabled)
            self._publish_observers(self._observers)

    @property
    def observers_enabled(self) -> bool:
        """Положение выключателя наблюдателей (``ICommandManager.observers_enabled``).

        Читается под ``_observers_lock``: идущее переключение дописывается целиком, и ``False`` не приходит
        раньше пустого снимка пути команды.
        """
        with self._observers_lock:
            return self._observers_enabled

    def _publish_observers(self, entries: tuple[tuple[str, Callable[[str, dict], None]], ...]) -> None:
        """Записать новый набор и снимок для пути команды. Зовётся только под ``_observers_lock``."""
        self._observers = entries
        self._live_observers = entries if self._observers_enabled else ()

    def _observe_plan(self, command_name: Any) -> tuple[str, Any] | None:
        """Режим наблюдения команды: ``(mode, tag)`` или ``None``, когда обработчика по имени нет.

        ``None`` снимает ``received`` и ``finished``; ``refused`` неизвестной команды идёт без этого поиска
        (``_is_unknown``, задача 1.3f).

        ``mode`` — ``"full"``, ``"off"`` или ``""`` (умолчание: любое другое значение ``observe``).
        Режим берётся у обработчика, найденного по имени команды; ``dispatch`` с ``strategy`` в
        сообщении или сценарием может выбрать другой обработчик (ограничение, README).
        """
        info = self.dispatcher.get_handler_info(command_name)
        if info is None:
            return None
        metadata = info.get("metadata")
        if not isinstance(metadata, dict):
            return "", ""
        observe = metadata.get("observe")
        mode = observe if isinstance(observe, str) and observe in ("full", "off") else ""
        return mode, metadata.get("observe_tag", "")

    def _notify(
        self,
        observers: tuple[tuple[str, Callable[[str, dict], None]], ...],
        phase: str,
        plan: Any,
        command_name: Any,
        message: Dict,
        *,
        refused_by: str = "",
        result: Any = None,
        ok: bool = False,
        dur_ms: float = 0.0,
        preempt_repeat: bool = False,
    ) -> Any:
        """Вызвать наблюдателей одной фазы по снимку ``observers``; вернуть режим вызова для следующих фаз.

        ``refused`` — у любой команды, кроме ``observe == "off"``; ``received`` и ``finished`` — только
        при ``observe == "full"``; у неизвестной команды — только ``refused`` с
        ``refused_by="unknown_command"`` (вызывающий передаёт готовый ``plan``, задача 1.3f). Каждый подписчик
        получает свою копию ``ctx``; ``data`` — по ссылке. Исключение подписчика ловится (только ``Exception``).
        ``preempt_repeat`` (F1c Д3) — аргумент замыкания повтора СТОП, не поле ``message``; в ``ctx`` есть всегда.
        """
        if plan is _UNREAD:
            try:
                plan = self._observe_plan(command_name)
            except Exception as exc:  # noqa: BLE001 — поправка 24: сбой поиска режима не меняет ответ
                # Менеджер после shutdown, нестроковое имя у PATTERN-обработчика и т.п.: у этой
                # команды фаз нет; учёт — как сбой наблюдателя с именем ``_plan``.
                self._observer_failed(_PLAN_OBSERVER, exc)
                plan = None
        if plan is None:
            return plan
        mode, tag = plan
        if mode == "off" or (phase != "refused" and mode != "full"):
            return plan
        # Задача 1.3g (поправки 92, 93): отправитель — ``author`` (его ставит реле PM, когда ``sender``
        # переписан пересыльщиком), иначе ``sender``; вход — ``origin``. Только ``str``, иначе ``""``.
        sender = message.get("author")
        if not isinstance(sender, str):
            sender = message.get("sender")
        origin = message.get("origin")
        ctx = {
            "command": command_name,
            "phase": phase,
            "refused_by": refused_by,
            "tag": tag,
            "sender": sender if isinstance(sender, str) else "",
            "origin": origin if isinstance(origin, str) else "",
            "data": message.get("data"),
            "result": result if isinstance(result, dict) else None,
            "ok": ok,
            "dur_ms": dur_ms,
            "preempt_repeat": preempt_repeat,
        }
        for name, callback in observers:
            try:
                callback(phase, dict(ctx))
            except Exception as exc:  # noqa: BLE001 — чужой сбой не отнимает ответ (ADR-CMD-008)
                self._observer_failed(name, exc)
        return plan

    def _observer_failed(self, name: str, exc: Exception) -> None:
        """Учесть сбой наблюдателя: метрика на каждый сбой, WARNING раз на имя за жизнь менеджера.

        Текст исключения, ``ctx`` и ``data`` в лог не идут — только имя типа исключения.
        """
        self._record_metric(_OBSERVER_ERRORS, tags={"observer": name})
        token = object()
        if self._observer_warned.setdefault(name, token) is token:  # первый сбой этого имени
            self._log_warning(f"Command observer '{name}' failed: {type(exc).__name__}", module=LOG_SOURCE)

    # Pickle (spawn на Windows): замок непикл-совместим, callback'и — чаще всего замыкания.
    # Образец — ``ObservableMixin.__getstate__``: копия уезжает без замка и без подписчиков.
    # ``_preempt_lock`` (F1g) — второй замок менеджера: в копию тоже не уезжает.
    _OBSERVER_STATE = ("_observers_lock", "_observers", "_live_observers", "_observer_warned", "_preempt_lock")

    def __getstate__(self) -> Dict[str, Any]:
        """Pickle: состояние миксина без замка и набора наблюдателей (задача 1.7)."""
        state = super().__getstate__()
        for key in self._OBSERVER_STATE:
            state.pop(key, None)
        return state

    def __setstate__(self, state: Dict[str, Any]) -> None:
        """Unpickle: новый замок, пустой набор наблюдателей, WARNING «раз на имя» — заново.

        Выключатель (``_observers_enabled``) переезжает как есть; подписчики — нет: их ставит
        владелец в новом процессе.
        """
        super().__setstate__(state)
        self._observers_lock = threading.Lock()
        self._observers = ()
        self._live_observers = ()
        self._observer_warned = {}
        self._preempt_lock = threading.Lock()

    def get_commands(self) -> List[Dict]:
        """
        Получение списка всех зарегистрированных команд.

        Returns:
            List[Dict]: Список словарей с информацией о каждом обработчике

        Example:
            commands = manager.get_commands()
            for cmd in commands:
                print(f"Command: {cmd['key']}")
        """
        return self.dispatcher.get_all_handlers()

    # ========================================================================
    # ДОПОЛНИТЕЛЬНЫЕ МЕТОДЫ
    # ========================================================================

    def get_stats(self) -> Dict[str, Any]:
        """
        Получение статистики командного менеджера.

        Returns:
            Dict[str, Any]: Статистика менеджера
        """
        commands = self.get_commands()
        base_stats = super().get_stats()  # Получаем статистику от BaseManager

        return {
            **base_stats,
            "process_name": self.process_name,  # Для обратной совместимости
            "total_commands": len(commands),
            "commands": [cmd.get("key", "") for cmd in commands],
            "dispatcher_strategy": self.dispatcher.default_strategy.value,
        }

    def get_command_info(self, command_name: str) -> Optional[Dict]:
        """
        Получение информации о конкретной команде.

        Args:
            command_name: Название команды

        Returns:
            Словарь с информацией о команде или None
        """
        return self.dispatcher.get_handler_info(command_name)

    def get_commands_by_tag(self, tag: str) -> List[Dict]:
        """
        Получение команд по тегу.

        Args:
            tag: Тег для фильтрации

        Returns:
            Список команд с указанным тегом
        """
        return self.dispatcher.get_handlers_by_tag(tag)

    def update_command_metadata(self, command_name: str, metadata: Dict[str, Any]) -> bool:
        """
        Обновление метаданных команды.

        Args:
            command_name: Название команды
            metadata: Новые метаданные

        Returns:
            True если обновлено, False в случае ошибки

        F1c Д6: чужое значение ``preempts`` не принимается, настоящее (команды стоп-класса) не стирается.
        Стоп-класс с ``key_from`` и ``manages_own_reply`` в новых метаданных — ``False`` + WARNING, метаданные
        прежние: эту пару отказывает и регистрация (повтор ответил бы на тот же запрос второй раз).
        """
        binding = self._preempt_binding(command_name) if self._preempts else None
        if binding is not None and binding[2] is not None and (metadata or {}).get("manages_own_reply"):
            self._log_warning(
                f"Command '{command_name}': metadata не обновлена — "
                f"manages_own_reply несовместим с preempts и key_from",
                module=LOG_SOURCE,
            )
            return False
        metadata = self._without_preempts_key(metadata)
        if binding is not None:
            metadata = dict(metadata or {})
            metadata["preempts"] = binding[1]
        return self.dispatcher.update_handler_metadata(command_name, metadata)

    def update_command_tags(self, command_name: str, tags: List[str]) -> bool:
        """
        Обновление тегов команды.

        Args:
            command_name: Название команды
            tags: Новые теги

        Returns:
            True если обновлено, False в случае ошибки
        """
        return self.dispatcher.update_handler_tags(command_name, tags)

    def overwrite_command(
        self,
        command_name: str,
        handler: Callable,
        expects_full_message: bool = False,
        metadata: Dict[str, Any] = None,
        efficiency: int = 0,
        tags: List[str] = None,
    ) -> bool:
        """
        Принудительная перезапись команды.

        Args:
            command_name: Название команды
            handler: Новый обработчик
            expects_full_message: Если True, обработчик получает всё сообщение
            metadata: Метаданные команды
            efficiency: Уровень эффективности
            tags: Список тегов

        Returns:
            True если перезаписано, False в случае ошибки

        Task 1.9a (ADR-CMD-006): перезапись снимает запись исполнителя — команда снова синхронная.
        F1c Д6: снимает и привязку ``preempts``; ключ ``preempts`` из ``metadata`` вызывающего убирается.
        """
        result = self.dispatcher.overwrite_handler(
            key=command_name,
            handler=handler,
            expects_full_message=expects_full_message,
            metadata=self._without_preempts_key(metadata),
            efficiency=efficiency,
            tags=tags,
        )
        if result:
            self._executors.pop(command_name, None)
            self._preempts.pop(command_name, None)
        return result
