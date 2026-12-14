"""
Универсальный диспетчер для обработки сообщений различного типа.

Поддерживает все стратегии одновременно с автоматическим выбором:
- EXACT_MATCH: Точное совпадение ключей (по умолчанию)
- PATTERN_MATCH: Сопоставление по регулярным выражениям
- FALLBACK_MATCH: Fallback с приоритетом эффективности
- CHAIN_MATCH: Цепочки выполнения (сценарии)

Автоматический выбор стратегии:
- По полю "strategy" в сообщении
- Если ключ не найден в обработчиках - проверка сценариев
- По умолчанию используется EXACT_MATCH
"""

from typing import Dict, Any, Callable, Optional, List, TYPE_CHECKING

if TYPE_CHECKING:
    from multiprocessing import Process
import time

from .scenarios import ScenarioManager
from ..interfaces import LOG_SOURCE
from ..types.types import DispatchStrategy, HandlerInfo, Scenario
from ..strategies import (
    ExactMatchStrategy,
    PatternMatchStrategy,
    FallbackMatchStrategy,
    ChainMatchStrategy,
    BaseStrategy,
)
from ...base_manager import BaseManager, ObservableMixin


class Dispatcher(BaseManager, ObservableMixin):
    """
    Универсальный диспетчер для обработки сообщений различного типа.

    Наследуется от BaseManager и использует ObservableMixin для:
    - Единообразия со всеми менеджерами системы
    - Автоматического логирования через ObservableMixin
    - Стандартного жизненного цикла (initialize/shutdown)

    Поддерживает все стратегии одновременно. Автоматически выбирает стратегию
    на основе сообщения или использует стратегию по умолчанию.

    Пример использования:
        dispatcher = Dispatcher("my_dispatcher")
        dispatcher.initialize()  # Инициализация менеджера

        # Регистрация обработчика (по умолчанию EXACT_MATCH)
        dispatcher.register_handler("process", lambda data: {"result": data})

        # Использование разных стратегий в одном сообщении
        result = dispatcher.dispatch({"command": "process", "data": {...}})
        result = dispatcher.dispatch({"command": "process", "strategy": "fallback", "data": {...}})

        # Работа со сценариями
        dispatcher.create_scenario("image_processing", "Обработка изображений")
        dispatcher.add_handler_to_scenario("image_processing", "preprocess", handler1, stage=1)
        result = dispatcher.dispatch({"command": "image_processing", "data": {...}})

        dispatcher.shutdown()  # Завершение работы менеджера

        # С поддержкой логирования и статистики
        dispatcher = Dispatcher(
            "my_dispatcher",
            # Канон — 'stats': self._record_metric адресует именно его. Имя
            # 'statistics' принимает только proxy_creator (публичные прокси), и
            # компонент по прежней редакции докстринга терял встроенные метрики
            # молча — в manager_call_failures (Н-6-сосед приёмки F1).
            managers={'logger': logger_manager, 'stats': stats_manager}
        )
    """

    def __init__(
        self,
        manager_name: str,
        process: Optional["Process"] = None,
        default_strategy: DispatchStrategy = DispatchStrategy.EXACT_MATCH,
        managers: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        config_manager: Optional[Any] = None,
    ):
        """
        Инициализация диспетчера.

        Args:
            manager_name: Уникальное имя менеджера (для BaseManager)
            process: Ссылка на родительский процесс (опционально, для BaseManager)
            default_strategy: Стратегия по умолчанию (используется если не указана в сообщении)
            managers: Словарь менеджеров {имя: менеджер} (например logger / error / statistics)
            config: Конфигурация включения/выключения функций {имя: bool}
            config_manager: Менеджер конфигурации для динамического обновления (зарезервировано)
        """
        BaseManager.__init__(self, manager_name=manager_name, process=process)

        ObservableMixin.__init__(self, managers=managers, config=config)

        self._config_manager = config_manager

        self._default_strategy = default_strategy

        # Инициализация всех стратегий с DI логгера от ObservableMixin
        _kw = dict(warn_log=self._log_warning, err_log=self._log_error)
        self._strategies: Dict[DispatchStrategy, BaseStrategy] = {
            DispatchStrategy.EXACT_MATCH: ExactMatchStrategy(manager_name, **_kw),
            DispatchStrategy.PATTERN_MATCH: PatternMatchStrategy(manager_name, **_kw),
            DispatchStrategy.FALLBACK_MATCH: FallbackMatchStrategy(manager_name, **_kw),
            DispatchStrategy.CHAIN_MATCH: ChainMatchStrategy(manager_name, **_kw),
        }

        # Хранилища для каждой стратегии
        self._handlers_storage: Dict[DispatchStrategy, Any] = {
            DispatchStrategy.EXACT_MATCH: {},  # Dict[str, HandlerInfo]
            DispatchStrategy.PATTERN_MATCH: [],  # List[HandlerInfo]
            DispatchStrategy.FALLBACK_MATCH: {},  # Dict[str, List[HandlerInfo]]
            DispatchStrategy.CHAIN_MATCH: None,  # Не используется, сценарии в отдельном хранилище
        }

        self._scenario_mgr = ScenarioManager()

    @property
    def default_strategy(self) -> DispatchStrategy:
        """Стратегия по умолчанию для регистрации и диспетчеризации без явного поля strategy."""
        return self._default_strategy

    @property
    def scenarios(self) -> Dict[str, Scenario]:
        """Словарь сценариев (имя → объект Scenario)."""
        return self._scenario_mgr.scenarios

    # ========================================================================
    # РЕАЛИЗАЦИЯ BaseManager - ЖИЗНЕННЫЙ ЦИКЛ
    # ========================================================================

    def initialize(self) -> bool:
        """
        Инициализация диспетчера.

        Инициализирует все стратегии и готовит диспетчер к работе.

        Returns:
            bool: True если инициализация успешна
        """
        try:
            self.is_initialized = True
            self._log_info(f"Dispatcher '{self.manager_name}' initialized")
            self._record_metric("dispatcher.initialization.success", tags={"name": self.manager_name})
            return True
        except Exception as e:
            # Task 1.3b: прежняя пара `_log_error` + `_track_error("...", error=e)`
            # роняла сигнатуру `_track_error(error, context=None)` — `error` уезжал
            # и позиционно, и по имени. `report_error` — один коннектор, этого
            # класса ошибки в вызывающем коде больше нет.
            self.report_error(e, context="dispatcher.initialize", name=self.manager_name)
            return False

    def _on_shutdown(self) -> bool:
        """
        Завершение работы диспетчера.

        Очищает все обработчики, сценарии и освобождает ресурсы.

        Returns:
            bool: True если завершение успешно
        """
        try:
            # Очищаем все обработчики
            for storage in self._handlers_storage.values():
                if isinstance(storage, dict):
                    storage.clear()
                elif isinstance(storage, list):
                    storage.clear()

            self._scenario_mgr.clear()

            # Очищаем стратегии
            self._strategies.clear()

            self.is_initialized = False
            self._log_info(f"Dispatcher '{self.manager_name}' shutdown completed")
            self._record_metric("dispatcher.shutdown.success", tags={"name": self.manager_name})
            return True
        except Exception as e:
            self.report_error(e, context="dispatcher.shutdown", name=self.manager_name)
            return False

    # ========================================================================
    # ДИСПЕТЧЕРИЗАЦИЯ
    # ========================================================================

    def _get_strategy_from_message(self, message: Dict[str, Any]) -> Optional[DispatchStrategy]:
        """
        Определить стратегию из сообщения.

        Args:
            message: Сообщение для обработки

        Returns:
            DispatchStrategy если указана в сообщении, None иначе
        """
        strategy_name = message.get("strategy")
        if not strategy_name:
            return None

        # Преобразуем строку в enum
        try:
            if isinstance(strategy_name, str):
                strategy_name = strategy_name.lower()
                for strategy in DispatchStrategy:
                    if strategy.value == strategy_name:
                        return strategy
        except (AttributeError, ValueError):
            pass

        return None

    def register_handler(
        self,
        key: str,
        handler: Callable,
        expects_full_message: bool = False,
        metadata: Dict[str, Any] = None,
        efficiency: int = 0,
        tags: List[str] = None,
        strategy: Optional[DispatchStrategy] = None,
    ) -> bool:
        """
        Регистрация обработчика.

        Args:
            key: Уникальный ключ обработчика
            handler: Функция-обработчик
            expects_full_message: Если True, обработчик получает всё сообщение
            metadata: Дополнительные метаданные
            efficiency: Уровень эффективности обработчика (для FALLBACK_MATCH)
            tags: Список тегов для группировки
            strategy: Стратегия для регистрации (если None - регистрируется в default_strategy)

        Returns:
            True если регистрация успешна, False в случае ошибки
        """
        self._log_debug(f"Registering handler: {key}", module=LOG_SOURCE)
        self._record_metric("dispatcher.handler.registration.attempts", tags={"key": key})

        target_strategy = strategy or self._default_strategy

        # CHAIN_MATCH не поддерживает прямую регистрацию
        if target_strategy == DispatchStrategy.CHAIN_MATCH:
            self._log_warning(f"Cannot register handler '{key}' directly in CHAIN_MATCH strategy", module=LOG_SOURCE)
            return False

        strategy_impl = self._strategies[target_strategy]
        storage = self._handlers_storage[target_strategy]

        try:
            result = strategy_impl.register_handler(
                key=key,
                handler=handler,
                expects_full_message=expects_full_message,
                metadata=metadata,
                efficiency=efficiency,
                tags=tags,
                handlers_storage=storage,
            )

            if result:
                self._log_debug(lambda: f"Handler '{key}' registered successfully", module=LOG_SOURCE)
                self._record_metric("dispatcher.handler.registration.success", tags={"key": key})
            else:
                self._log_warning(f"Failed to register handler '{key}'", module=LOG_SOURCE)
                self._record_metric("dispatcher.handler.registration.failed", tags={"key": key})

            return result
        except Exception as e:
            self.report_error(
                e,
                context="dispatcher.register_handler",
                module=LOG_SOURCE,
                key=key,
                strategy=target_strategy.value,
            )
            self._record_metric("dispatcher.handler.registration.errors", tags={"key": key})
            return False

    def log_registration_summary(self) -> None:
        """
        INFO-сводка регистрации — ОДНА строка, снимок таблицы хендлеров НА
        МОМЕНТ ВЫЗОВА, а не «итог бута»: следующий ``register_handler()``
        делает эту сводку устаревшей, и это ожидаемо — метод не хранит
        прошлое значение, каждый вызов считает таблицу заново.

        «Ровно один раз за ВОПЛОЩЕНИЕ» — свойство ТОЧКИ ВЫЗОВА, а не этого
        метода: флага «уже вызывалась» здесь нарочно нет (Task 3.2, К2, см.
        ``ICommandManager.log_registration_summary`` и её докстринг у
        ``CommandManager`` — та же семантика).

        Поздняя регистрация (горячая пересборка) сводкой не покрывается —
        о ней по-прежнему говорит построчный DEBUG у ``register_handler()``.
        Механизм, который приносит пачку регистраций, обязан сам сказать
        «+N/-M» (только он знает границы своей пачки) и вправе позвать эту
        сводку после неё — в Task 3.2 это не делается.

        У этого метода сегодня в проде НЕТ вызывающего: ``ProcessModule.run()``
        зовёт сводку регистрации только у ``CommandManager`` — вердикт CTO
        (Task 3.2, К2). ``CommandManager.register_command`` делегирует РОВНО
        в один вызов ``self.dispatcher.register_handler`` (этого класса),
        поэтому счётчики двух менеджеров равны по построению (стенд: 71/71,
        93/93 на всех восьми процессах прототипа) — вторая INFO-строка с тем
        же числом под другим существительным была бы загадкой для читателя
        лога, а не информацией. Метод остаётся публичным контрактом класса
        для самостоятельных владельцев ``Dispatcher`` вне ``CommandManager``
        (например, будущий прямой потребитель модуля) — отсутствие вызова
        из ``run()`` не значит «вызов потерян».
        """
        count = len(self.get_all_handlers())
        self._log_info(
            f"Dispatcher '{self.manager_name}' registration summary: {count} handlers",
            module=LOG_SOURCE,
        )

    def _find_handler_in_strategy(self, key: str, strategy: DispatchStrategy) -> Optional[HandlerInfo]:
        """Поиск обработчика в конкретной стратегии."""
        strategy_impl = self._strategies[strategy]
        storage = self._handlers_storage[strategy]

        if strategy == DispatchStrategy.CHAIN_MATCH:
            storage = self._scenario_mgr.scenarios

        return strategy_impl.find_handler(key, storage)

    def _find_handler(self, key: str) -> Optional[HandlerInfo]:
        """
        Поиск обработчика по всем стратегиям.

        Порядок проверки:
        1. EXACT_MATCH (самый быстрый)
        2. FALLBACK_MATCH
        3. PATTERN_MATCH
        4. CHAIN_MATCH (сценарии)
        """
        # 1. EXACT_MATCH
        handler = self._find_handler_in_strategy(key, DispatchStrategy.EXACT_MATCH)
        if handler:
            return handler

        # 2. FALLBACK_MATCH
        handler = self._find_handler_in_strategy(key, DispatchStrategy.FALLBACK_MATCH)
        if handler:
            return handler

        # 3. PATTERN_MATCH
        handler = self._find_handler_in_strategy(key, DispatchStrategy.PATTERN_MATCH)
        if handler:
            return handler

        # 4. Проверка сценариев
        if self._scenario_mgr.has_scenario(key):
            # Возвращаем специальный маркер для сценария
            return HandlerInfo(
                key=key,
                handler=lambda x: x,  # Заглушка, реальное выполнение в dispatch
                metadata={"is_scenario": True},
            )

        return None

    def dispatch(self, message: Dict[str, Any], key_field: str = "command", data_field: str = "data") -> Any:
        """
        Диспетчеризация с автоматическим выбором стратегии.

        Логика выбора:
        1. Если в сообщении есть поле "strategy" - используется указанная стратегия
        2. Если ключ не найден в обработчиках - проверка сценариев
        3. Иначе используется стратегия по умолчанию

        Args:
            message: Сообщение для обработки
            key_field: Поле в сообщении, содержащее ключ диспетчеризации
            data_field: Поле в сообщении, содержащее данные для обработки

        Returns:
            Результат работы обработчика или словарь с ошибкой
        """
        # 2.2 (Р2.2-10): часы длительности — perf_counter. Замеряемый интервал
        # короче шага time.time()/monotonic на Windows (~15.6 мс), и такие
        # разности ложатся на сетку часов: по бакетам они разложились бы
        # двумя столбиками (0.0 и 0.0156) вместо распределения. Значение
        # используется только как разность — эпоха perf_counter не важна.
        start_time = time.perf_counter()

        try:
            key = message.get(key_field)
            if not key:
                error_msg = f"Key field '{key_field}' not found"
                self._log_warning(error_msg, module=LOG_SOURCE)
                self._record_metric("dispatcher.dispatch.errors", tags={"error": "missing_key"})
                return {"status": "error", "reason": error_msg}

            self._log_debug(f"Dispatching message with key '{key}'", module=LOG_SOURCE, key=key)
            self._record_metric("dispatcher.dispatch.attempts", tags={"key": key})

            # 1. Проверка на явное указание сценария в сообщении
            explicit_scenario = message.get("scenario")
            if explicit_scenario and self._scenario_mgr.has_scenario(explicit_scenario):
                self._log_debug(f"Executing scenario '{explicit_scenario}'", module=LOG_SOURCE)
                result = self.dispatch_scenario(explicit_scenario, message, data_field)
                duration = time.perf_counter() - start_time
                self._record_timing(
                    "dispatcher.dispatch.scenario.duration",
                    duration,
                    tags={"scenario": explicit_scenario},
                )
                return result

            # 2. Проверка на сценарий по ключу (если ключ является сценарием)
            if self._scenario_mgr.has_scenario(key):
                self._log_debug(f"Executing scenario '{key}'", module=LOG_SOURCE)
                result = self.dispatch_scenario(key, message, data_field)
                duration = time.perf_counter() - start_time
                self._record_timing("dispatcher.dispatch.scenario.duration", duration, tags={"scenario": key})
                return result

            # 3. Определение стратегии из сообщения
            requested_strategy = self._get_strategy_from_message(message)

            # 4. Поиск обработчика
            if requested_strategy == DispatchStrategy.CHAIN_MATCH:
                # Явный запрос chain — ключ должен быть именем сценария
                if self._scenario_mgr.has_scenario(key):
                    self._log_debug(f"Executing scenario '{key}' via chain strategy", module=LOG_SOURCE)
                    result = self.dispatch_scenario(key, message, data_field)
                    duration = time.perf_counter() - start_time
                    self._record_timing("dispatcher.dispatch.scenario.duration", duration, tags={"scenario": key})
                    return result
                error_msg = f"No scenario '{key}' found for chain strategy"
                self._log_warning(error_msg, module=LOG_SOURCE, key=key)
                self._record_metric("dispatcher.dispatch.errors", tags={"error": "scenario_not_found", "key": key})
                return {"status": "error", "reason": error_msg}
            elif requested_strategy:
                # Другая явная стратегия — ищем только в ней
                handler_info = self._find_handler_in_strategy(key, requested_strategy)
            else:
                # Авто-детект по всем стратегиям
                handler_info = self._find_handler(key)

            if not handler_info:
                error_msg = f"No handler for key '{key}'"
                self._log_warning(error_msg, module=LOG_SOURCE, key=key)
                self._record_metric("dispatcher.dispatch.errors", tags={"error": "handler_not_found", "key": key})
                return {"status": "error", "reason": error_msg}

            # 5. Выполнение обработчика
            handler_data = message if handler_info.expects_full_message else message.get(data_field, {})
            result = handler_info.handler(handler_data)

            duration = time.perf_counter() - start_time
            self._log_debug(f"Dispatch completed for key '{key}' in {duration:.3f}s", module=LOG_SOURCE)
            self._record_timing("dispatcher.dispatch.duration", duration, tags={"key": key})
            self._record_metric("dispatcher.dispatch.success", tags={"key": key})

            return result

        except Exception as e:
            duration = time.perf_counter() - start_time
            error_msg = f"Dispatch failed: {str(e)}"
            # Поле называлось "message" в снятом _track_error — здесь оно
            # "request" ради ЯСНОСТИ, а не ради безопасности: коллизию с
            # позиционным параметром ``_log_error(self, message, **kwargs)``
            # механизм закрывает сам (_VOICE_RESERVED_NAMES разводит такое имя
            # префиксом field_). Именно этот сайт её и обнаружил.
            self.report_error(
                e,
                context="dispatcher.dispatch",
                module=LOG_SOURCE,
                key=key if "key" in locals() else None,
                request=str(message),
            )
            self._record_timing("dispatcher.dispatch.error_duration", duration)
            self._record_metric("dispatcher.dispatch.errors", tags={"error": "exception"})
            return {"status": "error", "reason": error_msg}

    # Методы для работы со сценариями (делегирование в ScenarioManager)

    def create_scenario(
        self,
        name: str,
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Создать новый сценарий."""
        return self._scenario_mgr.create_scenario(name, description, metadata)

    def delete_scenario(self, name: str) -> bool:
        """Удалить сценарий."""
        return self._scenario_mgr.delete_scenario(name)

    def get_scenario_info(self, name: str) -> Optional[Dict[str, Any]]:
        """Получить информацию о сценарии."""
        return self._scenario_mgr.get_scenario_info(name)

    def get_all_scenarios(self) -> List[Dict[str, Any]]:
        """Получить информацию обо всех сценариях."""
        return self._scenario_mgr.get_all_scenarios()

    def add_handler_to_scenario(
        self,
        scenario_name: str,
        handler_key: str,
        handler: Callable,
        stage: int,
        expects_full_message: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
    ) -> bool:
        """Добавить обработчик в сценарий на определенный этап."""
        return self._scenario_mgr.add_handler_to_scenario(
            scenario_name,
            handler_key,
            handler,
            stage,
            expects_full_message,
            metadata,
            tags,
        )

    def remove_handler_from_scenario(self, scenario_name: str, handler_key: str) -> bool:
        """Удалить обработчик из сценария."""
        return self._scenario_mgr.remove_handler_from_scenario(scenario_name, handler_key)

    def reorder_handler_in_scenario(self, scenario_name: str, handler_key: str, new_stage: int) -> bool:
        """Изменить порядок обработчика в сценарии."""
        return self._scenario_mgr.reorder_handler_in_scenario(scenario_name, handler_key, new_stage)

    def update_scenario_metadata(self, scenario_name: str, metadata: Dict[str, Any]) -> bool:
        """Обновить метаданные сценария."""
        return self._scenario_mgr.update_scenario_metadata(scenario_name, metadata)

    def update_scenario_description(self, scenario_name: str, description: str) -> bool:
        """Обновить описание сценария."""
        return self._scenario_mgr.update_scenario_description(scenario_name, description)

    def dispatch_scenario(
        self,
        scenario_name: str,
        message: Dict[str, Any],
        data_field: str = "data",
        stop_on_error: bool = True,
    ) -> Dict[str, Any]:
        """
        Выполнить сценарий - цепочку обработчиков по порядку.

        Args:
            scenario_name: Имя сценария для выполнения
            message: Сообщение для обработки
            data_field: Поле в сообщении, содержащее данные
            stop_on_error: Остановить выполнение при ошибке

        Returns:
            Словарь с результатами выполнения всех этапов
        """
        return self._scenario_mgr.dispatch_scenario(scenario_name, message, data_field, stop_on_error)

    # Методы для обновления обработчиков.
    # По умолчанию работают с default_strategy; параметр `strategy` (§11.11)
    # позволяет адресно обновлять хендлеры в PATTERN/FALLBACK-хранилищах —
    # раньше это было невозможно (хардкод default_strategy блокировал доступ).

    def _resolve_strategy(self, strategy: Optional[DispatchStrategy]) -> tuple["BaseStrategy", Any]:
        """Вернуть (реализацию стратегии, её хранилище) по ключу или default'у.

        Бросает KeyError только при неизвестном ключе — вызывающие методы
        ловят это нормализацией к False (несуществующая стратегия = нет хендлера).
        """
        target = strategy or self._default_strategy
        return self._strategies[target], self._handlers_storage[target]

    def update_handler_efficiency(
        self, key: str, new_efficiency: int, strategy: Optional[DispatchStrategy] = None
    ) -> bool:
        """Обновление уровня эффективности обработчика."""
        if (strategy or self._default_strategy) not in self._strategies:
            return False
        strategy_impl, storage = self._resolve_strategy(strategy)
        return strategy_impl.update_handler_efficiency(key, new_efficiency, storage)

    def update_handler_metadata(
        self, key: str, new_metadata: Dict[str, Any], strategy: Optional[DispatchStrategy] = None
    ) -> bool:
        """Обновление метаданных обработчика."""
        if (strategy or self._default_strategy) not in self._strategies:
            return False
        strategy_impl, storage = self._resolve_strategy(strategy)
        return strategy_impl.update_handler_metadata(key, new_metadata, storage)

    def update_handler_tags(self, key: str, new_tags: List[str], strategy: Optional[DispatchStrategy] = None) -> bool:
        """Обновление тегов обработчика."""
        if (strategy or self._default_strategy) not in self._strategies:
            return False
        strategy_impl, storage = self._resolve_strategy(strategy)
        return strategy_impl.update_handler_tags(key, new_tags, storage)

    def update_handler_function(
        self, key: str, new_handler: Callable, strategy: Optional[DispatchStrategy] = None
    ) -> bool:
        """Обновление функции-обработчика."""
        if (strategy or self._default_strategy) not in self._strategies:
            return False
        strategy_impl, storage = self._resolve_strategy(strategy)
        return strategy_impl.update_handler_function(key, new_handler, storage)

    def update_expects_full_message(
        self, key: str, expects_full: bool, strategy: Optional[DispatchStrategy] = None
    ) -> bool:
        """Обновление флага expects_full_message."""
        if (strategy or self._default_strategy) not in self._strategies:
            return False
        strategy_impl, storage = self._resolve_strategy(strategy)
        return strategy_impl.update_expects_full_message(key, expects_full, storage)

    def overwrite_handler(
        self,
        key: str,
        handler: Callable,
        expects_full_message: bool = False,
        metadata: Dict[str, Any] = None,
        efficiency: int = 0,
        tags: List[str] = None,
    ) -> bool:
        """Принудительная перезапись обработчика."""
        # Удаляем из всех стратегий
        for strategy, storage in self._handlers_storage.items():
            if strategy == DispatchStrategy.EXACT_MATCH and key in storage:
                del storage[key]
            elif strategy == DispatchStrategy.PATTERN_MATCH:
                storage[:] = [h for h in storage if h.key != key]
            elif strategy == DispatchStrategy.FALLBACK_MATCH and key in storage:
                del storage[key]

        # Регистрируем в default_strategy
        return self.register_handler(
            key=key,
            handler=handler,
            expects_full_message=expects_full_message,
            metadata=metadata,
            efficiency=efficiency,
            tags=tags,
        )

    def get_handler_info(self, key: str) -> Optional[Dict]:
        """Получение информации о конкретном обработчике."""
        handler_info = self._find_handler(key)
        if not handler_info:
            return None

        return {
            "key": handler_info.key,
            "metadata": handler_info.metadata,
            "expects_full_message": handler_info.expects_full_message,
            "efficiency": handler_info.efficiency,
            "tags": list(handler_info.tags),
            "stage": handler_info.stage,
        }

    def get_all_handlers(self) -> List[Dict]:
        """Получение информации обо всех обработчиках из всех стратегий."""
        all_handlers = []

        for strategy, storage in self._handlers_storage.items():
            if strategy == DispatchStrategy.CHAIN_MATCH:
                continue  # Сценарии обрабатываются отдельно

            strategy_impl = self._strategies[strategy]
            handlers = strategy_impl.get_all_handlers(storage)
            all_handlers.extend(handlers)

        return all_handlers

    def get_handlers_by_tag(self, tag: str) -> List[Dict]:
        """Получение обработчиков по тегу из всех стратегий."""
        all_handlers = []

        for strategy, storage in self._handlers_storage.items():
            if strategy == DispatchStrategy.CHAIN_MATCH:
                continue

            strategy_impl = self._strategies[strategy]
            handlers = strategy_impl.get_handlers_by_tag(tag, storage)
            all_handlers.extend(handlers)

        return all_handlers
