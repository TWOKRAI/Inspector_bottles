# -*- coding: utf-8 -*-
"""events.py — событийный канал driver'а: курсорные плоскости (B.1).

Ядро — :class:`EventHub` (композиция, как ``WatchController``): reader-поток пишет
(`emit`), читатели ходят курсорами (`page`) — недеструктивно и независимо друг от
друга. Аналог: K8s watch (resourceVersion + bookmarks), CDP event domains,
journald cursor.

Устройство:

  * **arrival-кольцо** — оригинальные push-сообщения в порядке прихода (плотный
    глобальный ``seq``). Источник для ``plane="all"`` (legacy-дренаж ``drain()``/
    ``events()`` удалён в F.1 — см. plans/backend-ctl-debug-console.md);
  * **плоскостные кольца** (:data:`PLANES`) — классифицированные view сообщений с
    плотным per-plane ``seq``: state / logs / errors / stats / telemetry / ui +
    ``other`` (всё, что не подошло ни под одну классификацию, — НЕ теряется молча).
    Плоскость ``journal`` push-сообщениями не наполняется: её пишет опрос
    (:mod:`backend_ctl.journal_feed`) через :meth:`EventHub.push_plane`, в ``all`` её нет;
  * **курсор** ``"plane:seq@gen"`` — позиция читателя. ``gen`` — токен поколения
    hub'а: реконнект пересоздаёт driver (и hub), нумерация начинается заново —
    курсор прежнего поколения даёт явный ``reset_required``, а не тихое чтение
    не с того места. Полный re-list после реконнекта — Phase D;
  * **dropped** — точная потеря ОТНОСИТЕЛЬНО КУРСОРА: плотный seq ⇒
    ``oldest_в_кольце − cursor − 1``. Переполнение кольца видно читателю, а не
    съедается молча (тот же класс «тихой слепоты», что чинил Phase 0);
  * **bookmark** — курсор «хвост сейчас»: начать читать только новое.

Классификация push'ей:

  * ``state.changed`` → ``state`` (сообщение целиком) + ``telemetry`` (каждая
    дельта отдельным ``telemetry.delta``-item — курсорное зеркало ingest-потока
    telemetry read-model, вход для B.2 ``metric_threshold``; удаление узла
    помечено ``deleted: True``). Из-за fan-out'а k дельт → k item'ов при общем
    maxlen плоскость telemetry вытесняется быстрее остальных: ``dropped``
    НЕсравним между плоскостями — это счётчик потери СВОЕЙ плоскости, не
    общий барометр системы;
  * ``log.record`` → ``logs``; ``ui.event`` → ``ui``;
  * ``observability.record`` → расщепляется ПО ``kind`` записей (log→logs,
    error→errors, stats→stats; без kind → other): смешанный батч даёт по view на
    плоскость, форма конверта (``data.records``) сохраняется. Оригинал в
    arrival-кольце НЕ расщепляется;
  * прочее (незнакомая команда, некарантинный поздний reply) → ``other``.

Синхронные подписчики (``subscribe``) получают ОРИГИНАЛЬНОЕ сообщение в
reader-потоке (колбэк не роняет reader) — контракт Ф1 Task 1.1 сохранён.

`_EventChannelMixin` остался публичным API driver'а — теперь это тонкие делегаты
в ``self._hub`` (хост заводит его в ``__init__``); транспортные ``_running``/
``_reader`` доезжают в hub предикатом ``alive`` (выход из бесконечного ожидания
на закрытом соединении). Legacy-дренаж ``events()``/``EventHub.drain()`` (единственный
потребитель ``alive``/блокирующего ожидания на ``_cv``) удалён в F.1 — единственный
публичный способ читать события теперь :meth:`events_page` (курсорный, недеструктивный).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import deque
from itertools import islice
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

# Логгер hub'а: голос вытеснения (Task 2.4) звучит сюда — конвенция та же,
# что у соседей (driver.py:80, transport.py:31): logging.getLogger(__name__).
_log = logging.getLogger(__name__)

# Колбэк подписчика на события (получает распарсенный push-dict).
EventCallback = Callable[[Dict[str, Any]], None]

# Команда live-хвоста наблюдаемости на проводе (Ф5.20b): процесс пушит записи
# логов/ошибок/статистики адресно подписчику ЭТИМ command (зеркало
# RecordForwardChannel.FORWARD_COMMAND). Строка-контракт, не импортируем из
# framework-канала — чтобы driver не тянул серверный модуль (Dict at Boundary).
OBSERVABILITY_RECORD_COMMAND: str = "observability.record"

# Зеркало Delta.to_dict(): new_value == '__MISSING__' → удаление узла. Литерал живёт
# здесь как единственный источник для driver.py и плоскостной классификации; импорт
# приватного маркера из state_store_module не нужен. Дрейф маркера ловит контракт-тест
# test_missing_marker_matches_state_store.
MISSING_MARKER: str = "__MISSING__"

#: Плоскости событий (B.1). ``other`` — сверх плана: события мимо классификации
#: обязаны остаться видимыми, а не пропасть молча.
PLANES: Tuple[str, ...] = ("state", "logs", "errors", "stats", "telemetry", "ui", "other", "journal")

#: Псевдо-плоскость «все события в порядке прихода» (arrival-кольцо, оригиналы).
ALL_PLANE: str = "all"

# kind записи наблюдаемости → плоскость (нормализатор record_display проставляет
# kind ∈ {log, error, stats}; чужой/отсутствующий kind → other).
_KIND_TO_PLANE: Dict[Any, str] = {"log": "logs", "error": "errors", "stats": "stats"}

# Размер страницы events_page: дефолт держит MCP-ответ компактным, потолок
# страхует контекст агента от заливки (response_format-лимиты целиком — Phase E).
_DEFAULT_PAGE_LIMIT = 100
_MAX_PAGE_LIMIT = 500

#: Порог затишья (сек) между вытеснениями ОДНОГО кольца, разделяющий эпизоды
#: вытеснения друг от друга (Task 2.4, вход Н3-2). Голос — WARNING в лог
#: ``backend_ctl.events`` — звучит один раз на эпизод: на первом вытеснении
#: после затишья дольше этого порога, а не на каждой вытесненной записи.
#: Эпизоды считаются независимо для каждого кольца (arrival и per-plane).
EVICTION_VOICE_QUIET_SEC: float = 30.0


def iter_state_deltas(msg: Any) -> List[Dict[str, Any]]:
    """Дельты push'а ``state.changed`` — ЕДИНСТВЕННЫЙ разборщик этого wire-контракта.

    Возвращает только dict-дельты с непустым строковым ``path``. Им пользуются
    плоскостная классификация, telemetry-ingest driver'а и предикаты
    ``await_condition`` — три независимых парсера разъезжались бы молча.
    """
    if not isinstance(msg, dict) or msg.get("command") != "state.changed":
        return []
    data = msg.get("data")
    deltas = data.get("deltas") if isinstance(data, dict) else None
    if not isinstance(deltas, list):
        return []
    out: List[Dict[str, Any]] = []
    for delta in deltas:
        if isinstance(delta, dict):
            path = delta.get("path")
            if isinstance(path, str) and path:
                out.append(delta)
    return out


def _is_int(value: Any) -> bool:
    """``int``, но не ``bool`` (``True`` — не номер ревизии)."""
    return isinstance(value, int) and not isinstance(value, bool)


def state_changed_revisions(msg: Any) -> tuple[int, int] | None:
    """Диапазон ревизий пакета ``state.changed``: ``(first_revision, revision)`` или ``None``.

    Берёт ``data.first_revision`` и ``data.revision`` конверта. ``None``, если это не
    ``state.changed``, нет любого из двух полей или любое не ``int`` (``bool`` не в счёт):
    пакет без валидного диапазона не база и не дыра, его просто пропускают. Всюду определена,
    исключений не бросает — разбор не должен стоить потери дельт пакета.
    ``iter_state_deltas`` не трогаем: у неё много вызовов, а дельты и ревизии — разные срезы конверта.
    """
    if not isinstance(msg, dict) or msg.get("command") != "state.changed":
        return None
    data = msg.get("data")
    if not isinstance(data, dict):
        return None
    first, revision = data.get("first_revision"), data.get("revision")
    if _is_int(first) and _is_int(revision):
        return first, revision
    return None


#: supervisor-переход, отмечающий, что процесс ВЕРНУЛСЯ новой инкарнацией и снова
#: эмитит события. ТОЛЬКО ``recovered`` — момент, с которого возможно чтение «сквозь»
#: границу инкарнации (ревью-фикс #3): ``crashed``/``gave_up`` означают, что процесс
#: МЁРТВ (новых событий инкарнации ещё/уже нет), поэтому ротация на них не закрывала
#: бы дополнительный долг, а лишь плодила бы reset-thrashing курсора в crash-loop.
_RESTART_BOUNDARY_EVENTS: frozenset = frozenset({"recovered"})


def _is_restart_boundary(msg: Dict[str, Any]) -> bool:
    """True, если push несёт supervisor-``recovered`` наблюдаемого процесса
    (``processes.<name>.supervisor.event``). Такой переход = новая инкарнация ожила →
    курсорные плоскости B.1 обязаны сброситься (§8), иначе курсор молча читает СКВОЗЬ
    границу рестарта (долг ревью B.1)."""
    for delta in iter_state_deltas(msg):
        path = delta.get("path")
        if isinstance(path, str) and path.endswith(".supervisor.event"):
            value = delta.get("new_value", delta.get("value"))
            if value in _RESTART_BOUNDARY_EVENTS:
                return True
    return False


def _classify(msg: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Разложить push-сообщение по плоскостям: список пар (plane, view).

    view для state/logs/ui/other — само сообщение (без копий); для
    observability.record — производный конверт с записями одной плоскости; для
    telemetry — производный ``telemetry.delta`` на каждую дельту: дельта в
    ``data``, удаление узла (:data:`MISSING_MARKER`) помечено ``deleted: True``
    — читатель (B.2 metric_threshold) не должен сравнивать строку-сентинел
    с числом.
    """
    cmd = msg.get("command")
    if cmd == "state.changed":
        views: List[Tuple[str, Dict[str, Any]]] = [("state", msg)]
        for delta in iter_state_deltas(msg):
            if delta.get("new_value") == MISSING_MARKER:
                delta = {**delta, "deleted": True}
            views.append(("telemetry", {"command": "telemetry.delta", "data": delta}))
        return views
    if cmd == "log.record":
        return [("logs", msg)]
    if cmd == "ui.event":
        return [("ui", msg)]
    if cmd == OBSERVABILITY_RECORD_COMMAND:
        return _classify_observability(msg)
    return [("other", msg)]


def extract_observability_records(data: Any) -> List[Dict[str, Any]]:
    """Развернуть конверт observability.record в плоский список записей.

    ``data.records`` (пачка из drain log/stats) и/или ``data.record`` (одиночная
    write-through запись error/critical) → список record-dict'ов в порядке
    поступления. ЕДИНСТВЕННЫЙ разборщик этого wire-контракта — им пользуются и
    плоскостная классификация здесь, и ``BackendDriver.observability_records``
    (два независимых парсера разъезжались бы молча).
    """
    if not isinstance(data, dict):
        return []
    records: List[Dict[str, Any]] = []
    batch = data.get("records")
    if isinstance(batch, list):
        records.extend(r for r in batch if isinstance(r, dict))
    single = data.get("record")
    if isinstance(single, dict):
        records.append(single)
    return records


def _classify_observability(msg: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Расщепить observability.record по kind записей (батч и/или одиночная).

    Каждая плоскость получает конверт прежней формы (``data.records`` — всегда
    список, одиночная ``data.record`` нормализуется в батч из одной), прочие ключи
    ``data`` и верхнего уровня сохраняются. Сообщение без разборных записей —
    целиком в ``other``.
    """
    data = msg.get("data")
    records = extract_observability_records(data)
    if not records:
        return [("other", msg)]

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        groups.setdefault(_KIND_TO_PLANE.get(rec.get("kind"), "other"), []).append(rec)
    base_data = {k: v for k, v in data.items() if k not in ("records", "record")}
    return [(plane, {**msg, "data": {**base_data, "records": group}}) for plane, group in groups.items()]


def _estimate_bytes(msg: Dict[str, Any]) -> int:
    """Оценка веса записи в кольце: длина JSON-представления (символы ≈ байты)."""
    try:
        return len(json.dumps(msg, ensure_ascii=False, default=str))
    except (TypeError, ValueError):  # цикл ссылок и т.п. — грубая оценка лучше нуля
        return len(repr(msg))


class EventHub:
    """Курсорные плоскости событий: недеструктивное повторяемое чтение с видимой потерей.

    Один Condition охраняет все кольца, счётчики и список подписчиков (наследник
    ``_events_cv``); на нём же будятся ожидающие при :meth:`wake` (close() driver'а).
    """

    def __init__(
        self,
        maxlen: int = 1000,
        *,
        alive: Optional[Callable[[], bool]] = None,
        clock: Callable[[], float] = time.monotonic,
        observation: Optional[Callable[[str], str]] = None,
        max_bytes_per_ring: int = 16_777_216,
    ) -> None:
        self._cv = threading.Condition()
        self._observation = observation
        self._last_record_ts: dict[str, float] = {}
        # Потолок байт на КАЖДОЕ кольцо (arrival и каждая плоскость) поверх maxlen
        # (Task 1.3a gui-service): тысяча многомегабайтных push'ей при одном maxlen
        # держала бы гигабайты. Оценка записи — длина json.dumps сообщения (одна на
        # emit, вне лока); вытеснение по байтам идёт тем же видимым путём, что по
        # maxlen (dropped по плотному seq + голос эпизода).
        self._max_bytes_per_ring = max_bytes_per_ring
        # Предикат «соединение ещё живо» — сохранён как часть контракта hub'а
        # (будущие блокирующие читатели поверх ``_cv``); legacy-``drain`` (единственный
        # потребитель) удалён в F.1.
        self._alive: Callable[[], bool] = alive if alive is not None else (lambda: False)
        # Часы голоса вытеснения (Task 2.4) — инъецируются, чтобы тесты не патчили
        # глобальный time.monotonic; дефолт совпадает с монотонными часами, которыми
        # уже меряют интервалы в проекте (см. Р2.2-10 плана telemetry-stage6).
        self._clock: Callable[[], float] = clock
        # plane/ALL_PLANE → время (в единицах self._clock) последнего вытеснения
        # этого кольца. Пусто, пока вытеснений не было. Читается только внутри
        # emit() под self._cv.
        self._last_eviction_ts: Dict[str, float] = {}
        # Токен поколения в курсорах: новый hub (реконнект) ⇒ старый курсор даёт
        # явный reset_required, а не тихое чтение с совпавшего по числу места.
        # §8: тот же токен ротируется на границе рестарта наблюдаемого процесса.
        self._gen = uuid.uuid4().hex[:6]
        self._gen_rotations = 0  # сколько раз токен ротирован из-за рестарта (диагностика)
        # Task 2.4: plane → seq на момент последней ротации поколения (граница
        # инкарнации). Источник resume_cursor в reset_required. Пусто, пока рестартов
        # не было: тогда возобновляться не с чего, и вызывающий читает с начала.
        self._gen_boundary: Dict[str, int] = {}

        self._arrival: Deque[Tuple[int, Dict[str, Any]]] = deque(maxlen=maxlen)
        self._gseq = 0  # плотный глобальный seq (arrival)
        self._rings: Dict[str, Deque[Tuple[int, Dict[str, Any]]]] = {p: deque(maxlen=maxlen) for p in PLANES}
        self._pseq: Dict[str, int] = dict.fromkeys(PLANES, 0)  # плотные per-plane seq
        # Байтовая бухгалтерия колец: размеры записей параллельно кольцу (тот же
        # maxlen — вытесняются синхронно) и нарастающая сумма. Только под self._cv.
        self._sizes: Dict[str, Deque[int]] = {k: deque(maxlen=maxlen) for k in (ALL_PLANE, *PLANES)}
        self._bytes: Dict[str, int] = dict.fromkeys((ALL_PLANE, *PLANES), 0)

        self._subscribers: List[EventCallback] = []
        self._event_errors = 0  # счётчик исключений колбэков (диагностика)

    # ---- Запись (reader-поток) ----

    def emit(self, msg: Dict[str, Any]) -> None:
        """Принять push: arrival-кольцо + классификация по плоскостям + подписчики.

        Вызывается из reader-потока. Исключение любого колбэка не роняет
        reader (глотается, инкрементит ``event_errors``) и не мешает остальным.

        Task 2.4 (вход Н3-2): вытеснение кольца (arrival ИЛИ любой плоскости)
        обязано прозвучать голосом — WARNING в лог ``backend_ctl.events`` — один
        раз на ЭПИЗОД (серия вытеснений без затишья дольше
        :data:`EVICTION_VOICE_QUIET_SEC`), а не на каждой вытесненной записи.
        Признак вытеснения — кольцо было ПОЛНЫМ до append (модульный докстринг,
        механика (б)): ``len(ring) == ring.maxlen`` перед вызовом ``append``.
        Решение «нужен ли голос» дешёвое (сравнение времени) и принимается под
        локом; сам вызов ``_log.warning`` — уже ВНЕ лока, тем же правилом, что
        и колбэки подписчиков ниже: логирование зовёт чужой код (хендлеры),
        и держать его под локом hub'а значило бы рисковать тем же классом
        проблем, ради которого колбэки уже вынесены наружу.
        """
        now = self._clock()
        # Оценка размера — ОДНА на emit и вне лока: сериализация большого push'а
        # не должна держать читателей page(). Плоскостные view (дельты telemetry)
        # платят ту же цену, что сообщение целиком — оценка сверху, не снизу.
        size = _estimate_bytes(msg)
        with self._cv:
            self._gseq += 1
            self._last_record_ts[ALL_PLANE] = time.time()
            evictions: List[Tuple[str, int]] = []
            if self._push_locked(ALL_PLANE, self._arrival, (self._gseq, msg), size):
                evictions.append((ALL_PLANE, self._gseq - len(self._arrival)))

            for plane, view in _classify(msg):
                self._last_record_ts[plane] = self._last_record_ts[ALL_PLANE]
                self._pseq[plane] += 1
                ring = self._rings[plane]
                if self._push_locked(plane, ring, (self._pseq[plane], view), size):
                    evictions.append((plane, self._pseq[plane] - len(ring)))

            voices = self._eviction_voices_locked(evictions, now)

            if _is_restart_boundary(msg):
                # §8: наблюдаемый процесс пересёк рестарт (supervisor.event) → ротируем
                # generation-токен. Курсоры «до рестарта» на следующем page() дадут
                # reset_required, а не прочитают молча через границу инкарнации —
                # закрытый долг ревью B.1. Событие-граница уже в кольцах (см. выше).
                self._gen = uuid.uuid4().hex[:6]
                self._gen_rotations += 1
                # Task 2.4: запомнить seq каждой плоскости на момент ротации — точку,
                # с которой начинается новая инкарнация. По ней строится resume_cursor
                # в reset_required: читатель возобновляется РОВНО с границы, а не
                # перечитывает весь ринг заново. Событие-граница уже добавлено выше,
                # поэтому его seq <= границы и в новую инкарнацию оно не попадёт.
                self._gen_boundary = {ALL_PLANE: self._gseq, **{p: self._pseq[p] for p in PLANES}}
            subscribers = list(self._subscribers)  # снимок под локом
            self._cv.notify_all()
        # Голос вытеснения — вне лока (Task 2.4), см. докстринг метода выше, и
        # ПЕРЕД колбэками подписчиков. Порядок содержательный: тревога звучит
        # ровно про то, что читатели отстают, и стоять в очереди ЗА этими же
        # читателями ей нельзя — медленный подписчик задерживал бы сообщение о
        # собственном отставании (находка ревью 2026-08-14, пункт 5).
        self._speak_evictions(voices)
        # Колбэки — вне лока: могут быть медленными и/или звать driver повторно.
        for cb in subscribers:
            try:
                cb(msg)
            except Exception:  # noqa: BLE001 — контракт: колбэк не роняет reader
                # Под локом: emit() публичен через dispatch_raw, значит «инкрементит
                # только reader-поток» больше не гарантия (симметрия с _late_replies).
                with self._cv:
                    self._event_errors += 1

    def push_plane(self, plane: str, view: Dict[str, Any]) -> None:
        """Положить view прямо в кольцо одной плоскости (источник — не push-сообщение).

        Arrival-кольцо, его ``seq`` и подписчики не затрагиваются. Потолки и голос
        вытеснения — те же, что в :meth:`emit`.

        Raises:
            ValueError: ``plane`` вне :data:`PLANES`.
        """
        if plane not in PLANES:
            raise ValueError(f"неизвестная плоскость {plane!r}, есть {list(PLANES)}")
        now = self._clock()
        size = _estimate_bytes(view)  # вне лока, как в emit()
        with self._cv:
            self._last_record_ts[plane] = time.time()
            self._pseq[plane] += 1
            ring = self._rings[plane]
            evictions: List[Tuple[str, int]] = []
            if self._push_locked(plane, ring, (self._pseq[plane], view), size):
                evictions.append((plane, self._pseq[plane] - len(ring)))
            voices = self._eviction_voices_locked(evictions, now)
            self._cv.notify_all()
        self._speak_evictions(voices)

    def _eviction_voices_locked(self, evictions: List[Tuple[str, int]], now: float) -> List[Tuple[str, int]]:
        """Какие из вытеснений открывают новый эпизод (нужен голос). Только под ``self._cv``."""
        # Эпизоды считаются НЕЗАВИСИМО для каждого кольца (arrival и каждая
        # плоскость свою временную метку). Внутри одного emit() один и тот
        # же ключ может вытесниться несколько раз (state.changed с k
        # дельтами вытесняет "telemetry" k раз) — первое вытеснение решает,
        # нужен ли голос, отметка времени сразу обновляется на "now", и
        # следующее в этом же вызове видит нулевой зазор → тот же эпизод,
        # повторного голоса не даёт.
        voices: List[Tuple[str, int]] = []
        for key, evicted in evictions:
            last = self._last_eviction_ts.get(key)
            if last is None or (now - last) > EVICTION_VOICE_QUIET_SEC:
                voices.append((key, evicted))
            self._last_eviction_ts[key] = now
        return voices

    def _speak_evictions(self, voices: List[Tuple[str, int]]) -> None:
        """WARNING о начале эпизода вытеснения. Зовётся ВНЕ лока."""
        # ОДНО push-сообщение может открыть эпизод сразу у НЕСКОЛЬКИХ колец
        # (arrival + плоскость, в которую классифицируется простое сообщение,
        # эвиктятся синхронно — оба впервые на одном и том же append) — тогда
        # это ОДИН вызов логгера с обоими именами, а не два отдельных. Отсюда
        # следствие, которое надо знать: число ЗАПИСЕЙ WARNING не равно числу
        # колец, поэтому алерт, считающий строки, недосчитает. Единица контракта
        # — «кольцо/эпизод», и проверять её надо по имени кольца в тексте.
        if voices:
            # Число — вытеснено НА МОМЕНТ ГОЛОСА, а голос звучит на ПЕРВОМ
            # вытеснении эпизода, поэтому оно почти всегда маленькое (живой
            # замер 2026-08-14: голос про 'telemetry' с числом 1, а за те же
            # 30 с кольцо потеряло 587). Голое «=1» читалось бы как «потеряно
            # одно событие» — счётчик, значащий не то, что написано.
            #
            # Адрес полной величины назван ТОЧНО: ``events_stats()`` покрывает и
            # плоскости, и arrival-кольцо, а ``system_overview → events_evicted``
            # строится только из ``planes`` и кольцо ``all`` не показывает — то
            # есть для 'all' был бы ложный адрес (находка ревью, пункт 1).
            # Величина названа нарастающим итогом, а не итогом эпизода: счётчик
            # кумулятивен за всю жизнь hub'а и эпизоды не разделяет.
            text = ", ".join(f"'{key}' (вытеснено {evicted} и растёт)" for key, evicted in voices)
            _log.warning(
                "кольца событий начали вытеснять: %s — читатели отстают; нарастающий итог по кольцу — в events_stats()",
                text,
            )

    def _push_locked(
        self, key: str, ring: Deque[Tuple[int, Dict[str, Any]]], entry: Tuple[int, Dict[str, Any]], size: int
    ) -> int:
        """Добавить запись в кольцо и вытеснить слева по maxlen И по байтам.

        Returns: сколько записей вытеснено (0 — вытеснения не было). Только под
        ``self._cv``. Вытеснение — всегда с левого края, поэтому seq в кольце
        остаётся плотным и ``dropped``/``evicted`` (seq − size) верны без
        отдельных счётчиков. Запись крупнее потолка вытесняет и саму себя:
        кольцо пустеет, потеря видна читателю через ``dropped``.
        """
        if ring.maxlen == 0:
            return 1  # кольцо нулевой ёмкости: запись вытеснена сразу, байтов не копим
        sizes = self._sizes[key]
        evicted = 0
        if len(ring) == ring.maxlen:
            # deque(maxlen) сам выкинет левый элемент на append — снять его байты.
            self._bytes[key] -= sizes[0]
            evicted += 1
        ring.append(entry)
        sizes.append(size)
        self._bytes[key] += size
        while ring and self._bytes[key] > self._max_bytes_per_ring:
            ring.popleft()
            self._bytes[key] -= sizes.popleft()
            evicted += 1
        return evicted

    def wake(self) -> None:
        """Разбудить ожидающих в drain(timeout): новых событий не будет (close())."""
        with self._cv:
            self._cv.notify_all()

    # ---- Подписчики (синхронные, reader-поток) ----

    def subscribe(self, callback: EventCallback) -> EventCallback:
        """Подписаться: callback зовётся на каждое push-сообщение (оригинал).

        Колбэк исполняется в reader-потоке — держи его лёгким (тяжёлую работу
        отдай в свой поток/очередь). Возвращает сам callback (хэндл для unsubscribe).
        """
        with self._cv:
            self._subscribers.append(callback)
        return callback

    def unsubscribe(self, callback: EventCallback) -> None:
        """Отписать ранее зарегистрированный callback (no-op, если его нет)."""
        with self._cv:
            try:
                self._subscribers.remove(callback)
            except ValueError:
                pass

    @property
    def event_errors(self) -> int:
        """Сколько раз колбэк подписчика бросил исключение (диагностика)."""
        return self._event_errors

    # ---- Курсорное чтение (B.1) ----

    def page(
        self,
        plane: Optional[str] = None,
        *,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Недеструктивная страница событий плоскости от курсора.

        Args:
            plane: имя плоскости (:data:`PLANES`) или ``"all"``/``None`` — все
                события в порядке прихода (оригинальные сообщения).
            cursor: ``next_cursor``/``bookmark`` прошлого ответа; ``None`` — с
                самого старого доступного (потеря до него — в ``dropped``).
            limit: максимум событий в странице (дефолт 100, потолок 500).

        Returns:
            ``{"success": True, "plane", "items": [{"seq", "event"}, ...], "count",
            "next_cursor", "dropped", "bookmark"}``. ``dropped`` — сколько событий
            между курсором и первым возвращённым вытеснено из кольца (читатель
            видит свою слепую зону). ЛЮБАЯ ошибка курсора (нечитаемый, чужое
            поколение, чужая плоскость, впереди потока) → error-dict c
            ``reset_required: True`` + ``bookmark`` — восстановление всегда одно:
            начать заново с ``cursor=null`` (полный re-list — Phase D). Неизвестная
            плоскость → error-dict со списком ``planes``.
        """
        plane_key = ALL_PLANE if plane is None else plane
        if plane_key != ALL_PLANE and plane_key not in self._rings:
            return {
                "success": False,
                "error": f"неизвестная плоскость {plane_key!r}",
                "planes": [ALL_PLANE, *PLANES],
            }
        try:
            page_limit = int(limit) if limit is not None else _DEFAULT_PAGE_LIMIT
        except (TypeError, ValueError):
            return {"success": False, "error": f"limit должен быть целым числом, получено {limit!r}"}
        page_limit = max(1, min(page_limit, _MAX_PAGE_LIMIT))

        # ВЕСЬ цикл «проверил поколение → прочитал кольцо → проштамповал next_cursor»
        # под ОДНИМ удержанием лока (Task 2.4). Раньше _parse_cursor читал self._gen
        # снаружи, и emit() успевал ротировать поколение в окне между проверкой и
        # чтением: курсор валидировался против старого gen, а данные и штамп приходили
        # из нового — читатель молча проезжал границу инкарнации. Ровно та слепота,
        # ради которой B.1 и вводил generation-токены.
        with self._cv:
            try:
                cursor_seq = self._parse_cursor(cursor, plane_key)
            except ValueError as exc:
                return self._reset_response_locked(plane_key, str(exc))

            ring = self._arrival if plane_key == ALL_PLANE else self._rings[plane_key]
            newest = self._gseq if plane_key == ALL_PLANE else self._pseq[plane_key]
            bookmark = self._fmt_cursor(plane_key, newest)
            if cursor_seq > newest:
                return self._reset_response_locked(
                    plane_key,
                    f"курсор {cursor!r} впереди потока (последний seq {newest}) — "
                    "вероятно, курсор прежнего соединения; начни заново с cursor=null",
                )
            ring_len = len(ring)
            oldest = ring[0][0] if ring_len else newest + 1
            dropped = max(0, oldest - (cursor_seq + 1))
            offset = max(cursor_seq + 1, oldest) - oldest  # плотный seq ⇒ индекс в деке
            selected = list(islice(ring, offset, offset + page_limit))

            items = [{"seq": s, "event": m} for s, m in selected]
            if items:
                next_seq = items[-1]["seq"]
            elif ring_len == 0:
                # Всё вытеснено: потеря уже сообщена в dropped — курсор вперёд, чтобы
                # не рапортовать одну и ту же слепую зону бесконечно.
                next_seq = newest
            else:
                next_seq = cursor_seq  # догнали хвост — курсор стабилен
            next_cursor = self._fmt_cursor(plane_key, next_seq)
            last_record_ts = self._last_record_ts.get(plane_key)

        reason = self._observation(plane_key) if self._observation else "unconfirmed"
        return {
            "observing": not reason,
            "observation_reason": reason or None,
            "last_record_ts": last_record_ts,
            "success": True,
            "plane": plane_key,
            "items": items,
            "count": len(items),
            "next_cursor": next_cursor,
            "dropped": dropped,
            "bookmark": bookmark,
        }

    def _reset_response_locked(self, plane_key: str, error: str) -> Dict[str, Any]:
        """Ответ ``reset_required`` с точкой возобновления. Только под ``self._cv``.

        ``resume_cursor`` — граница инкарнации: seq на момент последней ротации
        поколения. Восстановление по нему отдаёт ТОЛЬКО события новой инкарнации, тогда
        как прежнее «начни заново с cursor=null» вываливало читателю весь доступный ринг
        повторно — всё, что он уже видел до рестарта, приезжало по второму разу
        (регресс против удалённого drain(), Task 2.4).

        Границы нет (сброс не из-за ротации — например курсор прежнего соединения на
        свежем hub'е) → ключ не кладём: вызывающий откатится на полное перечитывание.
        """
        newest = self._gseq if plane_key == ALL_PLANE else self._pseq[plane_key]
        out: Dict[str, Any] = {
            "success": False,
            "error": error,
            "reset_required": True,
            "bookmark": self._fmt_cursor(plane_key, newest),
        }
        boundary = self._gen_boundary.get(plane_key)
        if boundary is not None:
            out["resume_cursor"] = self._fmt_cursor(plane_key, boundary)
        return out

    def _fmt_cursor(self, plane_key: str, seq: int) -> str:
        return f"{plane_key}:{seq}@{self._gen}"

    def _parse_cursor(self, cursor: Optional[Any], plane_key: str) -> int:
        """Курсор → seq. ValueError с обучающим текстом на любой неразборный вход.

        Принимается ТОЛЬКО полная форма ``plane:seq@gen`` — та, что выдают
        ``next_cursor``/``bookmark``. Усечённые формы (без ``@gen`` или без
        префикса плоскости) отвергаются: пропуск проверки поколения/плоскости
        означал бы тихое чтение не с того места — ровно тот класс слепоты,
        который B.1 устраняет.
        """
        if cursor in (None, "", 0):
            return 0
        text = str(cursor)
        if "@" not in text or ":" not in text:
            raise ValueError(
                f"нечитаемый курсор {cursor!r}: ожидаю полную форму 'plane:seq@gen' "
                "из next_cursor/bookmark прошлого ответа — начни заново с cursor=null"
            )
        text, _, gen = text.rpartition("@")
        if gen != self._gen:
            raise ValueError(
                f"курсор поколения {gen!r} не подходит к текущему {self._gen!r} "
                "(driver пересоздан после реконнекта) — начни заново с cursor=null"
            )
        prefix, _, seq_text = text.partition(":")
        if prefix != plane_key:
            raise ValueError(
                f"курсор плоскости {prefix!r} не подходит к чтению {plane_key!r} — у каждой плоскости своя нумерация"
            )
        if not seq_text.isdigit():
            raise ValueError(
                f"нечитаемый курсор {cursor!r}: ожидаю 'plane:seq@gen' из next_cursor/bookmark — "
                "начни заново с cursor=null"
            )
        return int(seq_text)

    # ---- Диагностика ----

    def stats(self) -> Dict[str, Any]:
        """Счётчики hub'а: per-plane seq/размер/вытеснено + arrival + подписчики.

        ``evicted`` выводится из плотного seq (``seq − size``) — отдельных
        счётчиков не нужно. Вход для system_overview (B.3). ``evicted``/``dropped``
        разных плоскостей НЕсравнимы между собой: telemetry получает k item'ов на
        одну state.changed с k дельтами и вытесняется пропорционально быстрее.
        """
        with self._cv:
            planes = {
                p: {"seq": self._pseq[p], "size": len(self._rings[p]), "evicted": self._pseq[p] - len(self._rings[p])}
                for p in PLANES
            }
            return {
                "planes": planes,
                "all": {"seq": self._gseq, "size": len(self._arrival), "evicted": self._gseq - len(self._arrival)},
                "subscribers": len(self._subscribers),
                "event_errors": self._event_errors,
                "gen_rotations": self._gen_rotations,
            }


class _EventChannelMixin:
    """Публичное API событийного канала driver'а — тонкие делегаты в ``self._hub``."""

    def _emit_event(self, msg: Dict[str, Any]) -> None:
        """Точка входа транспорта: push из reader-потока → hub (кольца + подписчики)."""
        self._hub.emit(msg)

    def subscribe(self, callback: EventCallback) -> EventCallback:
        """Подписаться на события: callback зовётся на каждое push-сообщение."""
        return self._hub.subscribe(callback)

    def unsubscribe(self, callback: EventCallback) -> None:
        """Отписать ранее зарегистрированный callback (no-op, если его нет)."""
        self._hub.unsubscribe(callback)

    def events_page(
        self,
        plane: Optional[str] = None,
        *,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Курсорная страница событий плоскости (см. :meth:`EventHub.page`)."""
        return self._hub.page(plane, cursor=cursor, limit=limit)

    def events_stats(self) -> Dict[str, Any]:
        """Счётчики событийного hub'а (см. :meth:`EventHub.stats`)."""
        return self._hub.stats()

    @property
    def event_errors(self) -> int:
        """Сколько раз колбэк подписчика бросил исключение (диагностика)."""
        return self._hub.event_errors


def page_with_reset_retry(page_fn: Any, cursor: Any) -> Dict[str, Any]:
    """Одна страница курсора с прозрачным перечитыванием при ``reset_required``.

    Курсор несёт generation-токен инкарнации hub'а. После реконнекта (или курсора
    чужого поколения) страница возвращается с ``success: False`` и требует начать
    заново — вызывающему знать про generation-токены не нужно, это деталь курсора.

    Единая реализация вместо двух копий (Task 2.3): один и тот же retry-цикл жил в
    ``mcp_tools._events`` и в ``driver.observability_records``, и правка в одном месте
    молча не доезжала до второго.

    ``page_fn`` принимает курсор и возвращает страницу. При сбросе используется
    ``resume_cursor`` страницы, если сервер его назвал (граница новой инкарнации),
    иначе ``None`` — перечитывание с начала доступного кольца.
    """
    page = page_fn(cursor)
    if not page.get("success", True):
        page = page_fn(page.get("resume_cursor"))
    return page


__all__ = [
    "EventHub",
    "_EventChannelMixin",
    "page_with_reset_retry",
    "EventCallback",
    "OBSERVABILITY_RECORD_COMMAND",
    "MISSING_MARKER",
    "PLANES",
    "ALL_PLANE",
    "EVICTION_VOICE_QUIET_SEC",
    "extract_observability_records",
    "iter_state_deltas",
    "state_changed_revisions",
]
