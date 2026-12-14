"""
Интерфейсы для CommandModule.

Определяют контракты для командных менеджеров и адаптеров.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, Callable, List, Optional

from ..base_manager.interfaces import IBaseManager
from ..observability_declarations import declare_log_source

#: Имя источника, которым модуль штампует свои записи (Ф2.6, решение Р-2.6-В).
#:
#: Объявлено ЗДЕСЬ, рядом с публичным контрактом, а не литералом на call-site.
#: До Ф2.6 строка ``"command_manager"`` была напечатана дважды: в шести штампах
#: внутри ``command_manager.py`` и ещё раз — в правиле маршрутизации. Расхождение
#: между копиями и есть «правило написано неправильно», а обнаружить его было
#: нечем: непойманное правило ничего не теряет, значит счётчику потерь расти не с
#: чего. Пока обе стороны берут строку отсюда, расходиться нечему.
#:
#: **Значение — точечное имя пакета, а не короткий ярлык** (Р-2.6-Д, правка после
#: ревью решений). Плоское имя — лист без поддерева: правило по префиксу на нём не
#: работает, и каждый новый файл модуля пришлось бы заводить в конфиге руками.
#: Точечное имя даёт обратное — правило ``multiprocess_framework.modules`` действует
#: на всё поддерево, а новый файл наследует его без единой правки. Так же выводят имя
#: логгера stdlib (``getLogger(__name__)``), logback (FQCN), .NET (``ILogger<T>``) и
#: OTel (``InstrumentationScope.name``); короткие ручки в индустрии существуют, но как
#: алиас КОНФИГА (Spring ``logging.group``) — у нас это задача 2.5, а не личность записи.
#:
#: В файл имя пишется сокращённым (``LoggerChannelSchema.name_max_len``): без этого
#: переход дал бы +4.7…16.4% к весу логов — замер там же.
LOG_SOURCE = declare_log_source(
    "multiprocess_framework.modules.command_module",
    owner=__name__,
)
"""Ф2.7: объявление активное — имя попадает в каталог источников процесса
(``declared_sources``), то есть видно ДО первой записи. Два модуля с одним
именем — отказ на импорте, а не молчаливый выбор по порядку импортов."""


class ICommandManager(IBaseManager, ABC):
    """
    Интерфейс для командных менеджеров.

    Определяет контракт для регистрации и выполнения команд.
    """

    @abstractmethod
    def register_command(
        self,
        command_name: str,
        handler: Callable,
        expects_full_message: bool = False,
        metadata: Dict[str, Any] = None,
        efficiency: int = 0,
        tags: List[str] = None,
        strategy: Optional[Any] = None,
        **kwargs,
    ) -> bool:
        """
        Регистрация новой команды.

        Args:
            command_name: Название команды
            handler: Функция-обработчик команды
            expects_full_message: Если True, обработчик получает всё сообщение
            metadata: Дополнительные метаданные команды
            efficiency: Уровень эффективности
            tags: Список тегов для группировки
            strategy: Стратегия для регистрации
            **kwargs: Дополнительные аргументы. У ``CommandManager`` — ``executor``, ``key_from``,
                ``targets`` (ADR-CMD-006/007) и ``preempts`` (F1c, ADR-CMD-009): команда класса «стоп» —
                имя исполнителя, чьи ждущие операции ключа снимаются до обработчика; ``preempts`` + ``key_from``
                без своего ``executor`` или ``preempts`` + ``targets="all"``. Неописанный параметр
                проглатывается молча.

        Returns:
            bool: Успешность регистрации
        """
        pass

    @abstractmethod
    def log_registration_summary(self) -> None:
        """
        Залогировать ОДНУ INFO-строку — снимок таблицы команд НА МОМЕНТ
        ВЫЗОВА, а не «итог бута»: следующая регистрация делает предыдущую
        сводку устаревшей, и это ожидаемо, не дефект.

        «Ровно один раз за ВОПЛОЩЕНИЕ» — свойство ТОЧКИ ВЫЗОВА (сегодня —
        ``ProcessModule.run()``, сразу после последней бутовой регистрации),
        а не этого метода: флага «уже вызывалась» здесь нарочно нет
        (Task 3.2, К2). Число в строке — литерал, посчитанный из текущей
        таблицы, не кеш от прошлого вызова.
        """
        pass

    @abstractmethod
    def stopped_after(self, message: Dict, executor_name: str, key: str) -> bool:
        """Был ли стоп ``(executor_name, key)`` принят позже общей команды (F1g, ADR-CMD-009).

        ``message`` — копия сообщения общей команды с ``preempts`` и ``targets="all"``; менеджер ставит
        в неё ``_preempt_accept: int`` на потоке приёма. ``True`` означает, что долю ключа в этой старой
        общей команде надо пропустить. Отсутствующий, булев, отрицательный или нечисловой номер — ``ValueError``.

        Pre: ``message`` — копия общей команды с ``preempts``, ``targets="all"`` и ``_preempt_accept: int >= 0``.
        Post: ``True`` — стоп ``(executor_name, key)`` принят позже общей команды; ``False`` — нет;
        некорректный номер — ``ValueError``.
        """
        pass

    @abstractmethod
    def handle_command(self, message: Dict, *, reply: Callable[[Any], None] | None = None) -> Any:
        """
        Обработка командного сообщения.

        Args:
            message: Сообщение для обработки
            reply: Task 1.9a (ADR-CMD-006) — приёмник результата для команды, зарегистрированной
                с исполнителем: тогда возврат — ``DEFERRED``, результат уйдёт через ``reply`` ровно
                один раз. Для команды без исполнителя не используется. Без ``reply`` результат
                возвращается всегда (``DEFERRED`` — никогда).

        Returns:
            Результат выполнения команды или сообщение об ошибке
        """
        pass

    @abstractmethod
    def get_commands(self) -> List[Dict]:
        """
        Получение списка всех зарегистрированных команд.

        Returns:
            Список словарей с информацией о командах
        """
        pass

    @abstractmethod
    def get_command_info(self, command_name: str) -> Optional[Dict]:
        """
        Получение информации о конкретной команде.

        Args:
            command_name: Название команды

        Returns:
            Словарь с информацией о команде или None
        """
        pass

    @abstractmethod
    def get_commands_by_tag(self, tag: str) -> List[Dict]:
        """
        Получение команд по тегу.

        Args:
            tag: Тег для фильтрации

        Returns:
            Список команд с указанным тегом
        """
        pass

    @abstractmethod
    def update_command_metadata(self, command_name: str, metadata: Dict[str, Any]) -> bool:
        """
        Обновление метаданных команды.

        Args:
            command_name: Название команды
            metadata: Новые метаданные

        Returns:
            True если обновлено, False в случае ошибки
        """
        pass

    @abstractmethod
    def update_command_tags(self, command_name: str, tags: List[str]) -> bool:
        """
        Обновление тегов команды.

        Args:
            command_name: Название команды
            tags: Новые теги

        Returns:
            True если обновлено, False в случае ошибки
        """
        pass

    @abstractmethod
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
        """
        pass

    @abstractmethod
    def add_observer(self, name: str, callback: Callable[[str, dict], None], /) -> None:
        """Подписать наблюдателя команд (задача 1.7, ADR-CMD-008).

        ``callback(phase, ctx)`` зовётся синхронно, без замка, в порядке подписки, на потоке
        события. Фазы: ``refused`` — обработчик не запускался (``key_missing`` или отказ
        исполнителя), у любой команды, кроме ``metadata["observe"] == "off"``; ``received``
        (до ``dispatch``) и ``finished`` (после учёта исхода) — только при
        ``metadata["observe"] == "full"``. ``ctx`` — всегда 11 ключей: ``command``, ``phase``,
        ``refused_by``, ``tag``, ``sender`` (``message["author"]``, иначе ``message["sender"]``),
        ``origin`` (вход команды), ``data`` (по ссылке), ``result``, ``ok``, ``dur_ms``,
        ``preempt_repeat`` (F1c: ``True`` только у фаз повтора СТОП, ADR-CMD-009).
        Callback обязан быть потокобезопасным, не блокировать, не менять ``data`` и ``result``.
        Сбой callback (``Exception``) не меняет ответ и ``reply``. При исполнении команды
        на рабочем это относится и к ``BaseException`` в ``received`` и ``finished``, включая повтор СТОП.

        Pre:  ``name`` — строка; ``callback`` вызываем с ``(phase, ctx)``.
        Post: ``callback`` входит в набор и зовётся на следующих фазах по правилам выше, пока
              наблюдатели включены (``set_observers_enabled``); прежний подписчик с этим именем
              больше не зовётся, место в порядке сохранено; идущий обход видит прежний снимок.

        Args:
            name: Имя подписчика; то же имя заменяет прежнего и сохраняет его место в порядке.
            callback: ``callback(phase: str, ctx: dict) -> None``.
        """
        pass

    @abstractmethod
    def remove_observer(self, name: str, /) -> bool:
        """Снять наблюдателя команд по имени; идущих вызовов не ждёт.

        Pre:  ``name`` — строка.
        Post: подписчика с этим именем в наборе нет; уже начатый обход может позвать его ещё раз.

        Args:
            name: Имя подписчика.

        Returns:
            bool: ``True`` — подписчик был и снят; ``False`` — такого имени нет.
        """
        pass

    @abstractmethod
    def set_observers_enabled(self, enabled: bool, /) -> None:
        """Включить или выключить вызовы всех наблюдателей; умолчание — включено.

        При выключателе — одна проверка на фазу, ``ctx`` не собирается; подписки сохраняются.

        Pre:  нет.
        Post: со следующей фазы наблюдатели зовутся при ``enabled`` и не зовутся без него; набор не меняется.

        Args:
            enabled: ``True`` — наблюдатели зовутся, ``False`` — нет.
        """
        pass

    @property
    @abstractmethod
    def observers_enabled(self) -> bool:
        """Положение выключателя наблюдателей (``set_observers_enabled``); только чтение.

        Pre:  нет.
        Post: ``True`` по умолчанию; после ``set_observers_enabled(x)`` — ``bool(x)``. ``False`` — со следующей
              фазы наблюдатели не зовутся. О наличии подписчиков свойство не говорит.
        """
        pass


# Публичный контракт модуля (Ф8 H.1 / NEW-10): перечислен явно, чтобы
# случайный top-level импорт не становился частью API.
__all__ = [
    "ICommandManager",
]
