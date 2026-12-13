"""subscription_manager.py — Управление подписками с glob-style matching.

Процессы подписываются на изменения в дереве состояний по паттернам путей.
Паттерны поддерживают wildcard-синтаксис:
  - '*'  — ровно один сегмент пути
  - '**' — ноль или более сегментов пути

SubscriptionManager потокобезопасен (RLock).
Дедупликация по subscriber — ответственность DeltaDispatcher (Task 4b).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache

from .delta import Delta

# ---------------------------------------------------------------------------
# Subscription — описание одной подписки
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Subscription:
    """Одна подписка процесса на изменения по паттерну.

    Attributes:
        sub_id: уникальный идентификатор подписки.
        pattern: паттерн пути, например 'cameras.*.config.*'.
        subscriber: имя процесса-подписчика.
        exclude_sources: кортеж источников, от которых подписчик
            НЕ хочет получать уведомления (например, свои собственные).
    """

    sub_id: str
    pattern: str
    subscriber: str
    exclude_sources: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Кэширование разбора паттернов
# ---------------------------------------------------------------------------


@lru_cache(maxsize=256)
def _split_pattern(pattern: str) -> tuple[str, ...]:
    """Разбивает паттерн по '.' и кэширует результат.

    Паттернов обычно мало (десятки), а match() вызывается тысячи раз,
    поэтому кэширование split даёт заметный выигрыш.
    """
    if not pattern:
        return ()
    return tuple(pattern.split("."))


# ---------------------------------------------------------------------------
# Рекурсивный матчер паттернов
# ---------------------------------------------------------------------------


def _match_pattern(pattern_segs: tuple[str, ...], path_segs: tuple[str, ...]) -> bool:
    """Рекурсивно проверяет совпадение паттерна с путём.

    Правила:
      - '*'  — совпадает ровно с одним сегментом (любым).
      - '**' — совпадает с 0, 1, 2, ... N сегментами.
      - Остальные сегменты — точное совпадение (case-sensitive).

    Args:
        pattern_segs: кортеж сегментов паттерна.
        path_segs: кортеж сегментов пути.

    Returns:
        True если паттерн совпадает с путём.
    """
    # Оба пустые — совпадение
    if not pattern_segs and not path_segs:
        return True

    # Паттерн пуст, путь нет — нет совпадения
    if not pattern_segs:
        return False

    head = pattern_segs[0]

    if head == "**":
        # '**' может поглотить 0 сегментов: пропускаем '**'
        if _match_pattern(pattern_segs[1:], path_segs):
            return True
        # '**' может поглотить 1+ сегментов: съедаем один сегмент пути
        return bool(path_segs and _match_pattern(pattern_segs, path_segs[1:]))

    # Паттерн не пуст, но путь кончился — нет совпадения
    if not path_segs:
        return False

    # '*' — любой один сегмент, или точное совпадение
    if head == "*" or head == path_segs[0]:
        return _match_pattern(pattern_segs[1:], path_segs[1:])

    return False


# ---------------------------------------------------------------------------
# Coverage-check: покрывает ли один паттерн множество путей другого
# ---------------------------------------------------------------------------


def _pattern_covers(cover_segs: tuple[str, ...], candidate_segs: tuple[str, ...]) -> bool:
    """Рекурсивно проверяет, покрывает ли cover множество путей candidate.

    Возвращает True ⟺ КАЖДЫЙ путь, который может сматчить ``candidate``,
    также матчится ``cover`` (множество путей candidate ⊆ множество путей cover).

    Реализация консервативна (soundness прежде всего): при любом сомнении
    возвращает False. Ложное «покрыто» привело бы к пропущенной серверной
    подписке и «мёртвому виджету» — поэтому покрытие заявляется только когда
    доказуемо для ВСЕХ путей candidate.

    Правила по сегментам:
      - '**' в cover покрывает 0+ сегментов candidate (две ветки: пропустить
        '**' либо поглотить один сегмент candidate);
      - '*' в cover покрывает РОВНО один сегмент candidate, если это '*' или
        литерал, но НЕ '**' (candidate '**' может развернуться в несколько
        сегментов — один cover-'*' их не гарантирует);
      - литерал в cover покрывает только тот же литерал в candidate (не '*'/'**');
      - candidate-сегмент '**' против cover-сегмента '*'/литерала → False.

    Args:
        cover_segs: сегменты покрывающего паттерна.
        candidate_segs: сегменты кандидата.

    Returns:
        True если cover покрывает все пути candidate.
    """
    # Оба исчерпаны — покрытие полное.
    if not cover_segs and not candidate_segs:
        return True

    # cover исчерпан, а у candidate остались сегменты — не покрыт.
    if not cover_segs:
        return False

    head = cover_segs[0]

    if head == "**":
        # '**' поглощает 0 сегментов: пропускаем '**'.
        if _pattern_covers(cover_segs[1:], candidate_segs):
            return True
        # '**' поглощает 1+ сегментов: съедаем один сегмент candidate.
        # Поглотить можно любой сегмент candidate, включая '*'/'**'.
        return bool(candidate_segs and _pattern_covers(cover_segs, candidate_segs[1:]))

    # head — '*' или литерал: требуется хотя бы один сегмент candidate.
    if not candidate_segs:
        return False

    cand_head = candidate_segs[0]

    # candidate '**' может развернуться в несколько сегментов — один '*'/литерал
    # cover покрыть это не может.
    if cand_head == "**":
        return False

    if head == "*":
        # '*' покрывает ровно один сегмент candidate ('*' или литерал, но не '**').
        return _pattern_covers(cover_segs[1:], candidate_segs[1:])

    # head — литерал: покрывает только тот же литерал (не '*'/'**').
    if cand_head == head:
        return _pattern_covers(cover_segs[1:], candidate_segs[1:])

    return False


# ---------------------------------------------------------------------------
# Статический префикс паттерна (до первого wildcard-сегмента)
# ---------------------------------------------------------------------------


def _static_prefix(pattern: str) -> str:
    """Выделяет статический префикс паттерна до первого wildcard-сегмента.

    Каждый путь, матчащий ``pattern``, обязан начинаться с этого префикса
    (литеральные сегменты матчатся буквально). Используется для адресного
    реплея: копировать не всё дерево, а только поддерево префикса.

    Примеры:
        'processes.cam.state.fps' → 'processes.cam.state.fps'  (нет wildcard)
        'processes.**'            → 'processes'
        'processes.*.fps'         → 'processes'
        '**' / '*'                → ''  (wildcard с первого сегмента)
        ''                        → ''

    Args:
        pattern: glob-паттерн пути.

    Returns:
        Точечный статический префикс (может быть пустой строкой).
    """
    segs: list[str] = []
    for seg in _split_pattern(pattern):
        if seg == "*" or seg == "**":
            break
        segs.append(seg)
    return ".".join(segs)


# ---------------------------------------------------------------------------
# SubscriptionManager
# ---------------------------------------------------------------------------


class SubscriptionManager:
    """Управление подписками с glob-style matching.

    Потокобезопасен — все мутирующие методы защищены RLock.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # sub_id → Subscription
        self._subscriptions: dict[str, Subscription] = {}
        # subscriber → set[sub_id] — индекс для быстрого unsubscribe_all
        self._by_subscriber: dict[str, set[str]] = {}
        # Local processes share the high-resolution performance counter.
        # A close can overtake a delayed create. Recent IDs distinguish concurrent
        # requests. On eviction, fail closed for older, not-yet-registered requests.
        self._closed: OrderedDict[str, int] = OrderedDict()
        self._retired_before = 0
        self._process_fences: dict[str, int] = {}

    def _retire(self, sub_id: str) -> None:
        if sub_id not in self._closed:
            self._closed[sub_id] = time.perf_counter_ns()
            if len(self._closed) > 4096:
                self._retired_before = self._closed.popitem(last=False)[1]

    def forget_process(self, subscriber: str) -> int:
        """Only after PM confirms death, before it creates the replacement."""
        with self._lock:
            self._process_fences[subscriber] = time.perf_counter_ns()
            return self.unsubscribe_all(subscriber)

    def subscribe(
        self,
        pattern: str,
        subscriber: str,
        exclude_sources: tuple[str, ...] = (),
        *,
        sub_id: str | None = None,
        issued_ns: int | None = None,
    ) -> str:
        """Создать подписку на паттерн.

        Args:
            pattern: glob-паттерн пути (например 'cameras.*.config.*').
            subscriber: имя процесса-подписчика.
            exclude_sources: источники, от которых НЕ нужны уведомления.

        Returns:
            sub_id — уникальный идентификатор подписки.
        """
        sub_id = sub_id or str(uuid.uuid4())
        sub = Subscription(
            sub_id=sub_id,
            pattern=pattern,
            subscriber=subscriber,
            exclude_sources=exclude_sources,
        )

        # Предварительно кэшируем разбор паттерна
        _split_pattern(pattern)

        with self._lock:
            existing = self._subscriptions.get(sub_id)
            if existing is not None:
                if existing != sub:
                    raise ValueError("subscription ID conflict")
                return sub_id
            if sub_id in self._closed:
                raise ValueError("subscription closed")
            if issued_ns is not None:
                boundary = max(self._retired_before, self._process_fences.get(subscriber, 0))
                if type(issued_ns) is not int or not boundary < issued_ns <= time.perf_counter_ns():
                    raise ValueError("obsolete subscription")
            self._subscriptions[sub_id] = sub
            if subscriber not in self._by_subscriber:
                self._by_subscriber[subscriber] = set()
            self._by_subscriber[subscriber].add(sub_id)

        return sub_id

    def unsubscribe(self, sub_id: str, *, owner: str | None = None) -> bool:
        """Удалить подписку по ID.

        Args:
            sub_id: идентификатор подписки.

        Returns:
            True если подписка была найдена и удалена, False если не найдена.
        """
        with self._lock:
            sub = self._subscriptions.get(sub_id)
            if owner is not None and sub is not None and sub.subscriber != owner:
                raise ValueError("subscription owner mismatch")
            if owner is not None:
                self._retire(sub_id)
            if sub is None:
                return False
            del self._subscriptions[sub_id]

            # Убираем из индекса по subscriber
            subscriber_subs = self._by_subscriber.get(sub.subscriber)
            if subscriber_subs is not None:
                subscriber_subs.discard(sub_id)
                if not subscriber_subs:
                    del self._by_subscriber[sub.subscriber]

            return True

    def unsubscribe_all(self, subscriber: str, *, issued_ns: int | None = None) -> int:
        """Удалить все подписки подписчика (при disconnect).

        Args:
            subscriber: имя процесса-подписчика.

        Returns:
            Количество удалённых подписок.
        """
        with self._lock:
            if issued_ns is not None and (
                type(issued_ns) is not int or issued_ns <= self._process_fences.get(subscriber, 0)
            ):
                return 0
            sub_ids = self._by_subscriber.pop(subscriber, None)
            if not sub_ids:
                return 0

            count = len(sub_ids)
            for sub_id in sub_ids:
                self._retire(sub_id)
                self._subscriptions.pop(sub_id, None)

            return count

    def match(self, delta: Delta) -> list[Subscription]:
        """Найти все подписки, совпадающие с путём дельты.

        Учитывает exclude_sources: если delta.source в exclude_sources
        подписки — подписка пропускается.

        Один subscriber с двумя матчащими подписками → обе вернутся
        (дедупликация — задача DeltaDispatcher).

        Args:
            delta: дельта изменения с path и source.

        Returns:
            Список совпавших подписок.
        """
        path_segs = tuple(delta.path.split(".")) if delta.path else ()

        with self._lock:
            # Копируем список подписок под локом, матчим без лока
            subs_snapshot = list(self._subscriptions.values())

        result: list[Subscription] = []
        for sub in subs_snapshot:
            # Фильтр по источнику
            if sub.exclude_sources and delta.source in sub.exclude_sources:
                continue

            pattern_segs = _split_pattern(sub.pattern)
            if _match_pattern(pattern_segs, path_segs):
                result.append(sub)

        return result

    def get_subscribers(self, path: str) -> set[str]:
        """Получить множество уникальных подписчиков для пути.

        Создаёт временную Delta с пустым source для матчинга.
        exclude_sources не применяется (source пустой).

        Args:
            path: путь в дереве состояний.

        Returns:
            Множество имён подписчиков.
        """
        # Создаём «фиктивную» дельту только для матчинга пути
        dummy_delta = Delta(
            path=path,
            old_value=None,
            new_value=None,
            source="",
        )
        matched = self.match(dummy_delta)
        return {sub.subscriber for sub in matched}

    @property
    def subscription_count(self) -> int:
        """Общее количество активных подписок."""
        with self._lock:
            return len(self._subscriptions)

    # -----------------------------------------------------------------------
    # Публичные снимки для shutdown / DevTools (ADR-SS-013)
    # Раньше StateStoreManager.shutdown и StateInspector.subscriptions лезли
    # к приватным `_lock` / `_subscriptions` / `_by_subscriber`.
    # Теперь публичный, потокобезопасный snapshot.
    # -----------------------------------------------------------------------

    def subscribers(self) -> list[str]:
        """Снимок имён подписчиков, у которых есть хотя бы одна подписка.

        Returns:
            Список имён процессов-подписчиков (без дубликатов, порядок не гарантируется).
        """
        with self._lock:
            return list(self._by_subscriber.keys())

    def all_subscriptions(self) -> list[Subscription]:
        """Снимок всех активных подписок.

        Returns:
            Список Subscription (frozen dataclass — безопасно отдавать наружу).
        """
        with self._lock:
            return list(self._subscriptions.values())


# ---------------------------------------------------------------------------
# Публичные алиасы для использования в health/, middleware/
# Избегаем утечки приватных имён (_match_pattern, _split_pattern)
# ADR-SS-004
# ---------------------------------------------------------------------------

match_pattern = _match_pattern
split_pattern = _split_pattern
pattern_covers_segs = _pattern_covers
static_prefix = _static_prefix


def pattern_covers(cover: str, candidate: str) -> bool:
    """Публичный алиас coverage-check по строковым паттернам (ADR-SS-004).

    True ⟺ множество путей ``candidate`` ⊆ множество путей ``cover``
    (см. :func:`_pattern_covers`). Консервативен: при сомнении → False.

    Args:
        cover: покрывающий glob-паттерн.
        candidate: проверяемый glob-паттерн.

    Returns:
        True если cover покрывает все пути candidate.
    """
    return _pattern_covers(_split_pattern(cover), _split_pattern(candidate))
