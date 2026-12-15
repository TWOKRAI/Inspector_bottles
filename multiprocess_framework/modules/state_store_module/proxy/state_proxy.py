"""state_proxy.py — Клиент StateStore для ProcessModule.

StateProxy живёт в каждом ProcessModule. Общается с StateStoreManager
через IPC (любой router, реализующий IRouter Protocol).
Кэширует подписанные пути для быстрого чтения.

IPC-протокол (Dict at Boundary):
  Отправка:  state.set / state.merge / state.subscribe / state.unsubscribe / state.get
  Получение: state.changed → on_state_changed()

ADR-SS-002: server_target — конфигурируемое имя процесса-сервера StateStore.
По умолчанию "ProcessManager" — для обратной совместимости.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterable
from typing import Any, Callable

from ...base_manager import BaseManager, ObservableMixin

# Единственная конкретная зависимость модуля от router_module. Развязка через
# ``IRouter`` сохраняется для ВСЕГО остального: прокси по-прежнему работает с
# любым дублем роутера, а этот тип нужен ровно для того, чтобы ОТЛИЧИТЬ ошибку
# программиста (вызов с приёмного потока) от отказа транспорта — их политики
# противоположны (см. :meth:`StateProxy._send_sync`). Цикла нет: router_module
# не импортирует state_store_module ни в одной точке (проверено 2026-08-23).
from ...router_module.core.router_manager import RouterReentrantRequestError
from ..core import iter_matches, match_pattern, pattern_covers, split_pattern
from ..core.delta import MISSING, STATE_ENVELOPE_MARKER, Delta
from ..core.leaf_copy import LeafCopy, flatten_leaves
from ..interfaces import IRouter, IStateProxy

# Sentinel для отличия "default не передан" от None
_SENTINEL = object()


class StateProxy(BaseManager, ObservableMixin, IStateProxy):
    """Клиент StateStore. Создаётся в каждом ProcessModule.

    Общается с StateStoreManager через IPC (любой IRouter).
    Кэширует подписанные пути для быстрого чтения.

    Пример использования:
        proxy = StateProxy("camera_0", router=router, server_target="ProcessManager")
        router.register_message_handler("state.changed", proxy.on_state_changed)

        # Запись
        proxy.set("cameras.0.config.fps", 30)

        # Подписка
        proxy.subscribe("cameras.0.**", my_callback)

        # Чтение (из кэша или IPC fallback)
        fps = proxy.get("cameras.0.config.fps", default=25)

    Coverage-check (`ensure_subscription` не шлёт второй `state.subscribe` под
    уже покрытым паттерном) работает ТОЛЬКО поверх `_confirmed_patterns` —
    паттернов, подтверждённых sync-подпиской. Если у процесса ни одной такой
    подписки нет (например GUI, где стартовые подписки sync=False — Task Т.3,
    `frontend/process.py`), coverage-check честно вырождается в «ничего не
    покрывает», см. `_find_covering_pattern`; `confirmed_pattern_count`
    позволяет увидеть это снаружи, не читая приватные поля.
    """

    def __init__(
        self,
        process_name: str,
        router: IRouter | None = None,
        server_target: str = "ProcessManager",
        manager_name: str | None = None,
        logger: Any = None,
    ) -> None:
        """
        Args:
            process_name: имя этого процесса (используется как sender и subscriber).
            router: реализация IRouter для IPC (None допустимо для тестов).
            server_target: имя процесса, в котором живёт StateStoreManager.
                По умолчанию "ProcessManager" (обратная совместимость, ADR-SS-002).
            manager_name: имя для BaseManager (по умолчанию StateProxy:<process_name>).
            logger: LoggerManager или ObservableMixin-совместимый объект.
        """
        BaseManager.__init__(self, manager_name=manager_name or f"StateProxy:{process_name}")
        ObservableMixin.__init__(self, managers={"logger": logger})
        self._process_name = process_name
        self._router = router
        self._server_target = server_target
        # Кэш подписанных данных: path → значение
        self._cache = LeafCopy()
        # Реестр callbacks: sub_id → список Callable[[list[Delta]], None]
        self._callbacks: dict[str, list[Callable]] = {}
        # sub_id → pattern (нужен для фильтрации входящих дельт по подписке)
        self._sub_patterns: dict[str, str] = {}
        # Список активных sub_id для shutdown cleanup
        self._sub_ids: list[str] = []
        # ensure_subscription refcount: pattern → server sub_id, pattern → счётчик.
        # Дедуп идемпотентных подписок: N подписчиков на один pattern → одна
        # серверная подписка, снимается при обнулении refcount.
        self._pattern_sub_id: dict[str, str] = {}
        self._pattern_refcount: dict[str, int] = {}
        # Обратная карта sub_id → pattern: O(1)-очистка ensure-реестра в
        # unsubscribe без линейного скана (5.20 review #10).
        self._sub_id_pattern: dict[str, str] = {}
        # Coverage-check (Ф-GUI-read-model 0.1): sub_id'ы «покрытых» паттернов —
        # локальные подписки БЕЗ серверного state.subscribe. Их дельты приезжают
        # потоком покрывающей ПОДТВЕРЖДЁННОЙ серверной подписки. Как они доходят
        # до потребителя, зависит от proxy: в базовом StateProxy их разводит
        # _invoke_callbacks (packet-wide локальный path-матч против _sub_patterns);
        # в GUI (GuiStateProxy с delta_sink) — delta_sink→bridge→GuiStateBindings
        # со своим матчером, а _invoke_callbacks не вызывается. Для таких sub_id
        # unsubscribe НЕ шлёт серверный state.unsubscribe (его там нет).
        self._covered_sub_ids: set[str] = set()
        # Подтверждённые сервером паттерны (Ф-GUI-read-model 0.1, угловое ревью):
        # паттерн попадает сюда ТОЛЬКО после успешного sync=True subscribe, когда
        # сервер вернул валидный sub_id. Async-подписки (sync=False) сюда НЕ
        # попадают — сервер их не подтвердил. Покрывающими в _find_covering_pattern
        # считаются исключительно подтверждённые паттерны: неподтверждённый широкий
        # паттерн (мог тихо не создаться на сервере) не должен «усыновлять» узкий и
        # оставлять его без потока дельт (латентный «мёртвый виджет»).
        self._confirmed_patterns: set[str] = set()
        self._confirmed_ids: set[str] = set()
        self._subscription_lock = threading.RLock()
        self._subscriptions_closed = False
        # Счётчик async-подписок (0.3): fire-and-forget subscribe не виден в
        # request-раундтрипе, отказ сервера не приходит немедленно — счётчик даёт
        # наблюдаемость (можно сверить с числом реально пришедших дельт).
        self._async_subscribe_count: int = 0
        # Счётчик ре-адопций covered-подписок (находка F, Task 3.3): растёт при
        # каждом снятии ПОДТВЕРЖДЁННОГО покрывающего паттерна, для которого хотя
        # бы одна covered-подписка требует переусыновления (на другой покрывающий
        # или собственную async-подписку). Наблюдаемость — как у
        # _async_subscribe_count, сверяется с логом [re-adopt].
        self._re_adopt_count: int = 0
        # Watch-from-revision (Ф4.9b, ADR-SS-014/015): revision последнего
        # успешно применённого пакета state.changed. None — ещё не было ни
        # одного пакета с revision (либо proxy только создан, либо все
        # входящие пакеты были от старых отправителей без revision).
        self._last_revision: int | None = None

        # --- Неблокирующая ресинхронизация (ADR-SS-022, 2026-08-23) ---
        # request_id ресинхронизации, ответ на которую ещё не пришёл. Не None =
        # «идёт ресинк»: второй запрос не отправляем (иначе на каждый разрыв в
        # шторме летел бы свой снимок всего поддерева).
        self._resync_inflight_id: str | None = None
        # Паттерны, снимок которых заказан текущей ресинхронизацией.
        self._resync_patterns: list[str] = []
        # Пути, изменённые дельтами ЗА ОКНО ожидания снимка: path → максимальная
        # revision дельты. Снимок не имеет права затереть значение свежее себя.
        self._resync_dirty: dict[str, int] = {}
        # То же для дельт-удалений: удаление приходит ОДНОЙ дельтой на корень
        # поддерева (TreeStore.delete), поэтому защищать надо и корень, и всё
        # под ним — иначе снимок воскресит листья снятого писателя.
        self._resync_dirty_deletes: dict[str, int] = {}
        # Журнал переполнен (см. _RESYNC_DIRTY_MAX) — защиту гарантировать больше
        # нельзя, снимок в этом заходе не применяется.
        self._resync_dirty_overflow: bool = False
        # Разрыв, обнаруженный ПОКА снимок в полёте: после его применения делаем
        # ровно один догоняющий заход (не N по числу разрывов).
        self._resync_again_pending: bool = False
        # R3c: сколько ОБНАРУЖЕННЫХ РАЗРЫВАМИ revision разрывов покрывает ресинк в полёте
        # (0 — ресинк не от разрыва, исход не классифицируется) и сколько разрывов
        # совместилось с ним (их классифицирует догоняющий заход). Числом, не флагом:
        # два совмещённых разрыва за окно — это два события, а не одно.
        self._resync_from_gaps: int = 0
        self._resync_again_gaps: int = 0
        # Классификация разрывов revision (R3c, ADR-SS-015 «пересмотрено 2026-11-21»).
        self._gap_detected_count: int = 0
        self._gap_diverged_count: int = 0
        self._gap_clean_count: int = 0
        self._gap_unclassified_count: int = 0
        # Троттлинг WARNING «diverged»: время последней строки и накопленное с неё.
        self._gap_warn_last: float | None = None
        self._gap_warn_pending: int = 0
        # Наблюдаемость ресинхронизации (сверяется с логом и метриками).
        self._resync_started_count: int = 0
        self._resync_coalesced_count: int = 0
        self._resync_completed_count: int = 0
        self._resync_failed_count: int = 0
        self._resync_overflow_count: int = 0
        self._resync_protected_paths_total: int = 0

    def initialize(self) -> bool:
        with self._subscription_lock:
            self._subscriptions_closed = False
        self.is_initialized = True
        return True

    # -------------------------------------------------------------------
    # Свойства
    # -------------------------------------------------------------------

    @property
    def process_name(self) -> str:
        """Имя этого процесса."""
        return self._process_name

    @property
    def cache(self) -> dict[str, Any]:
        """Копия текущего кэша (только для чтения/тестов)."""
        return self._cache.copy()

    @property
    def confirmed_pattern_count(self) -> int:
        """Число паттернов, реально подтверждённых сервером (Task Т.3).

        Единственный публичный способ снаружи отличить живую coverage-проверку
        от мёртвой: до этого свойства `_confirmed_patterns` было приватным, и
        оператор не мог узнать, покрывает ли что-нибудь хоть один паттерн, не
        читая внутренности прокси. Растёт только на подтверждённом sync=True
        `subscribe()` (валидный `sub_id` от сервера) — см. `_find_covering_pattern`.
        """
        return len(self._confirmed_patterns)

    @property
    def async_subscribe_count(self) -> int:
        """Число async-подписок (sync=False), отправленных с момента создания прокси.

        Публичная витрина `_async_subscribe_count` (Task Т.3): вместе с
        `confirmed_pattern_count` даёт оператору снаружи полную картину —
        сколько подписок ушло без ожидания подтверждения и сколько из НИХ (или
        из sync-подписок) сервер реально подтвердил. Монотонно растёт, не
        уменьшается при unsubscribe (это счётчик отправленных запросов, а не
        текущих активных подписок).
        """
        return self._async_subscribe_count

    @property
    def gap_detected_count(self) -> int:
        """Сколько раз обнаружен «разрыв revision» (R3c): каждое обнаружение, даже если ресинк не стартовал."""
        return self._gap_detected_count

    @property
    def gap_clean_count(self) -> int:
        """Разрывы, чей ресинк завершился снимком, НЕ изменившим кэш: точно ничего не потеряно (R3c)."""
        return self._gap_clean_count

    @property
    def gap_diverged_count(self) -> int:
        """Разрывы, чей ресинк изменил кэш (R3c).

        Потеря пакета ЛИБО штатное расхождение (дельта в полёте, собственная запись
        при ``exclude_self``) — клиент их не различает (ADR-SS-015).
        """
        return self._gap_diverged_count

    @property
    def gap_unclassified_count(self) -> int:
        """Разрывы, чей ресинк не дал применённого снимка: ошибка, таймаут, переполнение и т.п. (R3c)."""
        return self._gap_unclassified_count

    # -------------------------------------------------------------------
    # Запись
    # -------------------------------------------------------------------

    def set(self, path: str, value: Any) -> None:
        """Отправить state.set в StateStoreManager через IPC.

        Args:
            path: путь к узлу, например 'cameras.0.config.fps'.
            value: новое значение (должно быть pickle-совместимым).
        """
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.set",
            "data": {
                "path": path,
                "value": value,
                "source": self._process_name,
            },
        }
        self._send(msg)

    def merge(self, path: str, data: dict, *, replace_children: bool = False) -> None:
        """Отправить state.merge в StateStoreManager через IPC.

        Args:
            path: путь к поддереву.
            data: dict с ключами и значениями для слияния.
            replace_children: заменить переданные дочерние узлы целиком в одном снимке.
        """
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.merge",
            "data": {
                "path": path,
                "data": data,
                "source": self._process_name,
                # Ф7 G.2 шаг 4: явный маркер конверта — получатель не гадает по
                # наличию top-level path/data (см. STATE_ENVELOPE_MARKER).
                STATE_ENVELOPE_MARKER: True,
            },
        }
        if replace_children:
            msg["data"]["replace_children"] = True
        self._send(msg)

    def delete(self, path: str) -> None:
        """Отправить state.delete в StateStoreManager через IPC.

        Зеркало set()/merge() — тот же транспорт (fire-and-forget через
        _send), тот же source (имя процесса-отправителя). Приёмная сторона
        (TreeStore.delete, StateStoreManager.handle_state_delete, маршрут
        'state.delete', прун троттла) уже существует — этот метод достраивает
        единственное недостающее звено: клиентский вызов.

        Идемпотентен на сервере: удаление уже отсутствующего пути не
        ошибка (TreeStore.delete возвращает None, handler отвечает
        changed=False). На стороне прокси эквивалентно set()/merge() —
        асинхронная команда, без ожидания ответа.

        Args:
            path: точечный путь к узлу/поддереву, например
                'processes.cam0.state.plugins.capture'.
        """
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.delete",
            "data": {
                "path": path,
                "source": self._process_name,
            },
        }
        self._send(msg)

    # -------------------------------------------------------------------
    # Чтение
    # -------------------------------------------------------------------

    def get(self, path: str, default: Any = _SENTINEL, *, refresh: bool = False, timeout: float | None = None) -> Any:
        """Чтение значения. Сначала из кэша, потом IPC fallback.

        Args:
            path: путь к узлу.
            default: значение по умолчанию если путь не найден.
            refresh: запросить актуальное значение у сервера, даже если локальная копия существует.
            timeout: ограничение времени запроса, в секундах.

        Returns:
            Значение из кэша или IPC.

        Raises:
            KeyError: если путь не в кэше, default не передан, и router=None.
        """
        # Явное чтение с сервера не меняет порядок применения дельт к кэшу.
        if not refresh and path in self._cache:
            return self._cache[path]

        # Fallback: IPC-запрос
        if self._router is not None:
            request_id = str(uuid.uuid4())
            msg = {
                "type": "command",
                "sender": self._process_name,
                "targets": [self._server_target],
                "command": "state.get",
                "data": {
                    "path": path,
                    "request_id": request_id,
                },
            }
            response = self._send_sync(msg) if timeout is None else self._send_sync(msg, timeout=timeout)
            if response is not None and response.get("status") == "ok":
                return response["value"]

        # Возвращаем default или бросаем KeyError
        if default is not _SENTINEL:
            return default

        raise KeyError(f"Путь не найден в кэше: '{path}' (router={self._router!r})")

    def get_subtree(self, path: str) -> dict:
        """Запросить поддерево через IPC.

        Args:
            path: путь к поддереву.

        Returns:
            dict с содержимым поддерева, или пустой dict при ошибке/нет router.
        """
        return self._request_subtree({"path": path})

    def get_many(self, paths: Iterable[str], *, timeout: float | None = None) -> dict[str, Any]:
        """Прочитать точные пути одной ревизии без чтения или изменения кэша подписок.

        Ключи результата — полные пути. Отсутствующие пропускаются, явный None сохраняется.
        При потере ответа возвращается пустой словарь, без повторных запросов.
        """
        if isinstance(paths, str):
            raise TypeError("expected an iterable of paths, not a string")
        requested = list(dict.fromkeys(paths))
        if not requested:
            return {}  # Сервер трактует paths=[] как запрос всего дерева.
        for path in requested:
            if not isinstance(path, str) or any(part in ("", "*", "**") for part in path.split(".")):
                raise ValueError(f"expected an exact state path, got {path!r}")
        snapshot = self._request_subtree({"paths": requested}, timeout=timeout)
        return dict(pair for path in requested for pair in iter_matches(snapshot, path))

    def _request_subtree(self, selector: dict, *, timeout: float | None = None) -> dict:
        if self._router is None:
            return {}
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.get_subtree",
            "data": {**selector, "request_id": str(uuid.uuid4())},
        }
        response = self._send_sync(msg) if timeout is None else self._send_sync(msg, timeout=timeout)
        if isinstance(response, dict) and response.get("status") == "ok":
            value = response.get("value", {})
            return value if isinstance(value, dict) else {}
        return {}

    # -------------------------------------------------------------------
    # Подписки
    # -------------------------------------------------------------------

    def subscribe(
        self,
        pattern: str,
        callback: Callable[[list[Delta]], None],
        exclude_self: bool = True,
        sync: bool = True,
        *,
        timeout: float | None = None,
    ) -> str:
        """Подписаться на изменения по паттерну.

        1. Отправляет state.subscribe в StateStoreManager через IPC.
        2. Регистрирует callback локально по sub_id.
        3. exclude_self=True → exclude_sources=(self._process_name,).

        Args:
            pattern: glob-паттерн пути (например 'cameras.*.config.*').
            callback: функция, вызываемая при получении дельт.
            exclude_self: исключить изменения от этого же процесса.
            timeout: ограниченное ожидание с проверкой собственного ID.
                Проверить is_subscription_confirmed(id) до использования.
            sync: True (по умолчанию, обратная совместимость) — блокирующий
                request/response раундтрип: ждём sub_id сервера. False
                (Ф-GUI-read-model 0.2) — fire-and-forget: отправляем
                state.subscribe без ожидания ответа (не блокируем вызывающий
                поток, критично для Qt main thread), sub_id генерируется
                локально. Серверный replay/дельты приедут асинхронно штатным
                потоком state.changed. Отказ сервера в async-режиме не виден
                немедленно — виджет не «мёртв», а пуст до первой дельты.

        Returns:
            sub_id — строка-идентификатор подписки.
        """
        exclude_sources: list[str] = [self._process_name] if exclude_self else []

        if timeout is not None and (not sync or not 0 < timeout <= self._SYNC_REQUEST_TIMEOUT):
            raise ValueError("invalid synchronous subscription timeout")
        # Replay may arrive before the reply. Never hold the lock over IPC.
        local_sub_id = str(uuid.uuid4())
        with self._subscription_lock:
            if self._subscriptions_closed:
                raise RuntimeError("StateProxy closed")
            self._callbacks[local_sub_id] = [callback]
            self._sub_patterns[local_sub_id] = pattern
            self._sub_ids.append(local_sub_id)

        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.subscribe",
            "data": {
                "sub_id": local_sub_id,
                "issued_ns": time.perf_counter_ns(),
                "pattern": pattern,
                "subscriber": self._process_name,
                "exclude_sources": exclude_sources,
            },
        }

        if self._router is None:
            self._log_debug(f"StateProxy.subscribe: router=None, подписка '{pattern}' только локальная")
        elif not sync:
            # Fire-and-forget (0.2): не блокируем поток раундтрипом. sub_id
            # локальный, серверный ответ не ждём; ошибку транспорта ловит _send
            # (лог-error), отсутствие серверной подписки проявится как пустой
            # виджет до первой дельты, а не как зависание GUI.
            self._send(msg)
            # Наблюдаемость async-подписок (0.3): счётчик + метрика + INFO-лог с
            # чётким маркером. Async — штатный путь (не ошибка), поэтому уровень
            # INFO, а не WARNING (иначе флуд на каждый непокрытый bind); отказ
            # сервера всё равно не виден немедленно — счётчик позволяет сверить
            # число async-подписок с числом пришедших дельт.
            self._async_subscribe_count += 1
            self._record_metric("state_proxy.async_subscribe")
            self._log_info(
                f"StateProxy '{self._process_name}': [async-subscribe] '{pattern}' "
                f"(sub_id={local_sub_id}, ответа сервера не ждём; "
                f"всего async-подписок={self._async_subscribe_count})"
            )
        else:
            try:
                response = self._send_sync(msg) if timeout is None else self._send_sync(msg, timeout=timeout)
            except Exception:
                self.unsubscribe(local_sub_id)
                raise
            returned = response.get("sub_id") if response and response.get("status") == "ok" else None
            if not isinstance(returned, str) or not returned or (timeout is not None and returned != local_sub_id):
                self._log_warning(
                    f"StateProxy '{self._process_name}': подписка на '{pattern}' не подтверждена сервером "
                    f"(sub_id={local_sub_id}, response={response})"
                )
                return local_sub_id
            with self._subscription_lock:
                if local_sub_id not in self._callbacks:
                    return local_sub_id
                if returned != local_sub_id:
                    # Legacy server. Never overwrite another registration.
                    if returned in self._callbacks:
                        return local_sub_id
                    self._callbacks[returned] = self._callbacks.pop(local_sub_id)
                    self._sub_patterns[returned] = self._sub_patterns.pop(local_sub_id)
                    self._sub_ids[self._sub_ids.index(local_sub_id)] = returned
                    local_sub_id = returned
                self._confirmed_ids.add(local_sub_id)
                self._confirmed_patterns.add(pattern)
        return local_sub_id

    def is_subscription_confirmed(self, sub_id: str) -> bool:
        """Only an acknowledged live registration, even for equal patterns."""
        with self._subscription_lock:
            return sub_id in self._confirmed_ids

    def unsubscribe(self, sub_id: str, *, timeout: float | None = None) -> bool | None:
        """Remove locally first. With timeout retry the same ID until confirmed absent."""
        if timeout is not None and not 0 < timeout <= self._SYNC_REQUEST_TIMEOUT:
            raise ValueError("invalid unsubscribe timeout")
        with self._subscription_lock:
            self._callbacks.pop(sub_id, None)
            removed_pattern = self._sub_patterns.pop(sub_id, None)
            if sub_id in self._sub_ids:
                self._sub_ids.remove(sub_id)
            self._confirmed_ids.discard(sub_id)
            was_confirmed = removed_pattern is not None and removed_pattern in self._confirmed_patterns
            if (
                removed_pattern is not None
                and was_confirmed
                and not any(self._sub_patterns.get(key) == removed_pattern for key in self._confirmed_ids)
            ):
                self._confirmed_patterns.discard(removed_pattern)
            else:
                was_confirmed = False
        if removed_pattern is not None:
            # Ре-адопция covered-подписок (находка F, Task 3.3): снятие ПОСЛЕДНЕГО
            # sub_id подтверждённого покрывающего паттерна могло осиротить
            # covered-подписки, которые он покрывал, — без этого шага они молча
            # остаются без потока дельт (снятая покрывающая больше не стримит).
            if was_confirmed:
                self._readopt_orphaned_covered_subscriptions(removed_pattern)

        # Чистим refcount-реестр, если этот sub_id был ensure-подпиской —
        # иначе прямой unsubscribe оставил бы висячий pattern → refcount.
        # O(1) через обратную карту (не линейный скан на каждый unsubscribe).
        pat = self._sub_id_pattern.pop(sub_id, None)
        if pat is not None:
            self._pattern_sub_id.pop(pat, None)
            self._pattern_refcount.pop(pat, None)

        # Покрытая (local-only) подписка (0.1): серверной подписки за этим sub_id
        # нет — снимаем только локальную регистрацию, IPC state.unsubscribe не шлём
        # (иначе спурьёзное сообщение с несуществующим sub_id + лишний IPC).
        if sub_id in self._covered_sub_ids:
            self._covered_sub_ids.discard(sub_id)
            return

        # IPC-отписка
        if self._router is not None:
            msg = {
                "type": "command",
                "sender": self._process_name,
                "targets": [self._server_target],
                "command": "state.unsubscribe",
                "data": {"sub_id": sub_id, "subscriber": self._process_name},
            }
            if timeout is not None:
                reply = self._send_sync(msg, timeout=timeout)
                return bool(reply and reply.get("status") == "ok" and reply.get("sub_id") == sub_id)
            self._send(msg)
        return False if timeout is not None else None

    def ensure_subscription(
        self,
        pattern: str,
        callback: Callable[[list[Delta]], None] | None = None,
        exclude_self: bool = True,
    ) -> str:
        """Идемпотентная подписка на pattern с refcount.

        Если на этот pattern уже есть подписка — переиспользует её серверный
        sub_id (второй state.subscribe НЕ отправляется), добавляет callback (если
        задан) и инкрементит refcount. Иначе создаёт новую подписку.

        Закрывает класс ошибок «панель мертва, забыли wildcard»: потребитель
        (например GUI-биндинг) вызывает ensure_subscription на свой pattern —
        подписка гарантированно существует, дубли схлопываются по refcount.
        Снятие — release_subscription с тем же pattern.

        Args:
            pattern: glob-паттерн пути.
            callback: опциональный callback (для GUI-доставки через delta_sink
                можно не передавать — важно лишь наличие серверной подписки).
            exclude_self: исключить изменения от этого же процесса (учитывается
                только при СОЗДАНИИ подписки; для существующей — first-wins).

        Returns:
            sub_id серверной подписки (общий для всех ensure на этот pattern).
        """
        existing = self._pattern_sub_id.get(pattern)
        if existing is not None:
            if callback is not None:
                self._callbacks.setdefault(existing, []).append(callback)
            self._pattern_refcount[pattern] = self._pattern_refcount.get(pattern, 0) + 1
            return existing

        cb = callback if callback is not None else (lambda _deltas: None)

        # Coverage-check (0.1): если активная ПОДТВЕРЖДЁННАЯ серверная подписка уже
        # покрывает этот pattern — не слать второй state.subscribe. Реальная
        # гарантия доставки покрытому паттерну = покрывающая подтверждённая
        # серверная подписка стримит эти пути в proxy; далее в базовом StateProxy
        # их разводит _invoke_callbacks (packet-wide локальный path-матч против
        # _sub_patterns), а в GUI (GuiStateProxy с delta_sink) —
        # delta_sink→bridge→GuiStateBindings со своим матчером.
        # Соображения:
        #  - Кандидаты покрытия — только ПОДТВЕРЖДЁННЫЕ паттерны (_confirmed_patterns,
        #    заполняются в subscribe() при валидном серверном sub_id): стартовые
        #    wildcard'ы processes.**/system.** заводятся прямым sync=True subscribe()
        #    (frontend/process.py) ДО открытия вкладок и подтверждаются. Async
        #    (sync=False) паттерны не подтверждены — не покрывают (fallback на
        #    собственную async-подписку), чтобы тихо не создавшаяся на сервере
        #    подписка не оставила узкий паттерн без потока дельт.
        #  - Из кандидатов исключаем сами «покрытые» (local-only) sub_id — покрывать
        #    может только реальная серверная подписка, реально стримящая дельты.
        #  - Консервативно ограничиваемся exclude_self=True (единственный режим
        #    покрывающих в проде): покрытый паттерн наследует exclude_sources
        #    покрывающего потока; при exclude_self=False создаём свою подписку,
        #    чтобы не потерять self-sourced дельты (худший случай — лишняя
        #    подписка, никогда не «мёртвый виджет»).
        covering = self._find_covering_pattern(pattern) if exclude_self else None
        if covering is not None:
            local_sub_id = str(uuid.uuid4())
            self._callbacks[local_sub_id] = [cb]
            self._sub_patterns[local_sub_id] = pattern
            self._sub_ids.append(local_sub_id)
            self._pattern_sub_id[pattern] = local_sub_id
            self._pattern_refcount[pattern] = 1
            self._sub_id_pattern[local_sub_id] = pattern
            self._covered_sub_ids.add(local_sub_id)
            self._log_debug(
                f"StateProxy '{self._process_name}': '{pattern}' покрыт активной "
                f"подпиской '{covering}' — серверный state.subscribe не отправлен "
                f"(local sub_id={local_sub_id})"
            )
            return local_sub_id

        # Не покрыт — создаём серверную подписку. sync=False (0.2): fire-and-forget,
        # не блокируем вызывающий поток (Qt main thread) IPC-раундтрипом.
        sub_id = self.subscribe(pattern, cb, exclude_self=exclude_self, sync=False)
        self._pattern_sub_id[pattern] = sub_id
        self._pattern_refcount[pattern] = 1
        self._sub_id_pattern[sub_id] = pattern
        return sub_id

    def _find_covering_pattern(self, new_pattern: str) -> str | None:
        """Найти активную ПОДТВЕРЖДЁННУЮ серверную подписку, покрывающую new_pattern (0.1).

        Покрывающими считаются только паттерны из _confirmed_patterns —
        подписки, которые сервер реально подтвердил валидным sub_id (см.
        subscribe(), sync=True). Дополнительно исключаются local-only «покрытые»
        (_covered_sub_ids, они и так не подтверждены) и точное совпадение с
        new_pattern (его обрабатывает refcount-ветка выше). Async-подписки
        (sync=False) НЕ подтверждены — они могли тихо не создаться на сервере,
        поэтому не покрывают узкие паттерны (иначе латентный «мёртвый виджет»:
        узкий не получил своей подписки, а покрывающая не стримит дельт).
        Coverage-проверка консервативна (см. pattern_covers): ложное «покрыто»
        невозможно.

        ЧЕСТНО ОБЪЯВЛЕННАЯ ДЕГРАДАЦИЯ (Task Т.3, plans/observation-port/plan.md):
        если `_confirmed_patterns` пуст (ни одна подписка данного процесса не
        подтверждена sync-путём — ровно так у GUI после перевода четырёх
        стартовых подписок на sync=False, Task Т.3), эта функция ВСЕГДА
        возвращает None — «ничего ничего не покрывает». Проверка при этом не
        падает и не логирует ничего особого: она молча и честно вырождается.
        Следствие для `ensure_subscription`: КАЖДЫЙ её вызов создаёт свою
        серверную подписку — цена дублирующихся серверных подписок платится
        оператором. Это НЕ чинится в рамках Т.3 — задача называет цену, а не
        устраняет её (перенос подписки туда, где уже есть приёмник, снят из
        рамок правкой шагов `ProcessModule.initialize()`, которая сама вне
        рамок Т.3 по формулировке ТЗ).

        Args:
            new_pattern: паттерн, для которого ищем покрытие.

        Returns:
            Строку покрывающего паттерна или None, если покрытия нет.
        """
        for sub_id, active_pattern in self._sub_patterns.items():
            if sub_id in self._covered_sub_ids:
                continue  # сам покрытый — не может быть источником потока
            if active_pattern not in self._confirmed_patterns:
                continue  # неподтверждённый (async) — не гарантирует поток дельт
            if active_pattern == new_pattern:
                continue  # точное совпадение — не сюда (refcount-ветка)
            if pattern_covers(active_pattern, new_pattern):
                return active_pattern
        return None

    def _readopt_orphaned_covered_subscriptions(self, removed_pattern: str) -> None:
        """Восстановить поток covered-подпискам, осиротевшим при снятии removed_pattern.

        Вызывается из unsubscribe() ТОЛЬКО когда только что снят ПОСЛЕДНИЙ sub_id
        ПОДТВЕРЖДЁННОГО покрывающего паттерна (removed_pattern уже убран из
        _confirmed_patterns к моменту вызова). До этой правки (находка F
        Fable-ревью 2026-07-16) covered-подписка, которую покрывал ТОЛЬКО этот
        паттерн, молча оставалась без потока дельт навсегда — сервер её никогда
        не подтверждал (у неё нет собственного sub_id), а последний источник
        покрывающих пакетов исчез.

        Для каждой covered-подписки (_covered_sub_ids) заново ищем покрывающий
        паттерн (_find_covering_pattern уже учитывает актуальный, урезанный
        _confirmed_patterns):
          - найден другой подтверждённый покрывающий → переусыновление
            бесплатно: его серверная подписка уже стримит пакеты, которые
            _invoke_callbacks локально фильтрует по pattern подписки — никакого
            нового IPC не нужно, только наблюдаемость;
          - не найден ни один → подписка реально осиротела, ей нужен
            собственный поток — отправляем async state.subscribe (паттерн 0.2)
            и убираем sub_id из _covered_sub_ids (дальнейший unsubscribe(sub_id)
            должен слать серверный state.unsubscribe, раз своя подписка есть).

        Args:
            removed_pattern: паттерн, только что снятый из _confirmed_patterns
                (только для сообщения в логе — что вызвало осиротение).
        """
        for sub_id in list(self._covered_sub_ids):
            pattern = self._sub_patterns.get(sub_id)
            if pattern is None:
                continue  # сама снимаемая подписка уже выпала из _sub_patterns
            covering = self._find_covering_pattern(pattern)
            if covering is not None:
                self._re_adopt_count += 1
                self._log_info(
                    f"StateProxy '{self._process_name}': [re-adopt] '{pattern}' "
                    f"(sub_id={sub_id}) переусыновлён на другой подтверждённый "
                    f"покрывающий паттерн '{covering}' (снят '{removed_pattern}'; "
                    f"всего re-adopt={self._re_adopt_count})"
                )
                continue
            self._reactivate_covered_subscription(sub_id, pattern, removed_pattern)

    def _reactivate_covered_subscription(self, sub_id: str, pattern: str, removed_pattern: str) -> None:
        """Отправить осиротевшей covered-подписке собственный async state.subscribe.

        Вызывается из _readopt_orphaned_covered_subscriptions, когда для sub_id
        не осталось НИ ОДНОГО подтверждённого покрывающего паттерна. Использует
        ТОТ ЖЕ sub_id, что уже зарегистрирован в _callbacks/_sub_patterns/
        _sub_ids (потребитель мог сохранить его для release_subscription) — в
        отличие от subscribe(), который всегда генерирует новый локальный
        sub_id, поэтому здесь IPC-конверт собирается вручную.

        Args:
            sub_id: существующий локальный sub_id covered-подписки.
            pattern: её glob-паттерн.
            removed_pattern: паттерн, снятие которого вызвало осиротение (для лога).
        """
        self._covered_sub_ids.discard(sub_id)
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.subscribe",
            "data": {
                "pattern": pattern,
                "subscriber": self._process_name,
                "sub_id": sub_id,
                "issued_ns": time.perf_counter_ns(),
                # Covered-подписки создаются только при exclude_self=True (см.
                # docstring ensure_subscription) — то же консервативное допущение
                # сохраняется при ре-адопции.
                "exclude_sources": [self._process_name],
            },
        }
        self._send(msg)
        self._async_subscribe_count += 1
        self._re_adopt_count += 1
        self._record_metric("state_proxy.re_adopt")
        self._log_info(
            f"StateProxy '{self._process_name}': [re-adopt] '{pattern}' (sub_id={sub_id}) "
            f"осиротел после снятия покрывающего паттерна '{removed_pattern}' — отправлена "
            f"собственная async-подписка (всего re-adopt={self._re_adopt_count}, "
            f"async-подписок={self._async_subscribe_count})"
        )

    def release_subscription(
        self,
        pattern: str,
        callback: Callable[[list[Delta]], None] | None = None,
    ) -> bool:
        """Уменьшить refcount ensure-подписки; при 0 — снять серверную подписку.

        Идемпотентна: release неизвестного pattern — no-op (False).

        Args:
            pattern: glob-паттерн, ранее переданный в ensure_subscription.
            callback: если задан — снять именно этот callback из подписки.

        Returns:
            True если серверная подписка снята (refcount обнулился), иначе False.
        """
        sub_id = self._pattern_sub_id.get(pattern)
        if sub_id is None:
            return False

        if callback is not None:
            cbs = self._callbacks.get(sub_id)
            if cbs is not None:
                try:
                    cbs.remove(callback)
                except ValueError:
                    pass

        self._pattern_refcount[pattern] = self._pattern_refcount.get(pattern, 0) - 1
        if self._pattern_refcount[pattern] <= 0:
            # unsubscribe сам подчистит _pattern_sub_id/_pattern_refcount
            self.unsubscribe(sub_id)
            return True
        return False

    # -------------------------------------------------------------------
    # Обработка входящих сообщений
    # -------------------------------------------------------------------

    def on_state_changed(self, msg: dict) -> None:
        """Вызывается при получении state.changed от StateStoreManager.

        Регистрируется как message_handler в Router:
            router.register_message_handler("state.changed", proxy.on_state_changed)

        1. Десериализует дельты из msg["data"]["deltas"].
        2. Устаревший пакет ("в полёте" во время предыдущего resync, MED-3,
           ревью 2026-07-11) — игнорируется целиком: revision конверта не
           продвигает состояние клиента дальше уже известного, применение
           таких дельт поверх более свежего resync-снимка регрессировало бы
           кэш. Без обновления кэша, без callbacks, без нового resync.
        3. Иначе — дельты пакета ВСЕГДА применяются к кэшу и доставляются в
           callbacks (инвариант (б), ревью 2026-07-11: пакет никогда не
           проглатывается из-за решения о запуске resync — раньше при
           обнаруженном разрыве дельты этого же пакета терялись целиком).
        4. Проверяется непрерывность revision по диапазону [first_revision,
           revision] пакета — при обнаруженном разрыве ДОПОЛНИТЕЛЬНО (не
           взамен шага 3) запускается resync как подстраховка для путей,
           которые мог задеть действительно потерянный пакет.

        Args:
            msg: IPC-сообщение с полем data.deltas.
        """
        deltas = self._deserialize_deltas(msg)
        if not deltas:
            return

        data = msg.get("data", {})
        envelope_revision = data.get("revision")

        if envelope_revision is not None and self._is_stale_envelope(envelope_revision):
            self._log_debug(
                f"StateProxy '{self._process_name}': устаревший пакет revision={envelope_revision} "
                f"(last={self._last_revision}) — игнорирую (в полёте до предыдущего resync)"
            )
            return

        self._update_cache(deltas)
        self._invoke_callbacks(deltas)

        if envelope_revision is not None:
            first_revision = data.get("first_revision", envelope_revision)
            self._advance_revision_and_maybe_resync(first_revision, envelope_revision)

    # -------------------------------------------------------------------
    # Watch-from-revision + resync (Ф4.9b, ADR-SS-014/015, пересмотрено 2026-07-11)
    # -------------------------------------------------------------------

    def _is_stale_envelope(self, envelope_revision: int) -> bool:
        """MED-3 (ревью 2026-07-11): пакет "в полёте" во время предыдущего resync.

        Сценарий: сервер отправил пакет P (revision=6), затем клиент по
        ДРУГОЙ причине обнаружил разрыв и ресинкнулся (снимок сервера уже на
        revision=9, _last_revision=9). Пакет P доставляется ПОСЛЕ ресинка
        (переупорядочение на IPC-уровне — очереди с приоритетами не
        гарантируют строгий порядок). Его revision=6 <= уже известного 9 —
        применение P поверх свежего снимка откатило бы кэш к устаревшим
        значениям.

        Args:
            envelope_revision: msg["data"]["revision"] (int).

        Returns:
            True — пакет устарел, применять/доставлять нельзя.
        """
        return self._last_revision is not None and envelope_revision <= self._last_revision

    def _advance_revision_and_maybe_resync(self, first_revision: int, envelope_revision: int) -> None:
        """Продвинуть _last_revision и, при обнаруженном разрыве, ДОПОЛНИТЕЛЬНО ресинкнуться.

        ВАЖНО: к моменту вызова этого метода дельты ТЕКУЩЕГО пакета уже
        применены к кэшу и доставлены в callbacks (см. on_state_changed,
        инвариант (б)) — resync здесь ТОЛЬКО подстраховка для путей, которые
        мог задеть действительно потерянный пакет, а не источник истины для
        уже обработанного пакета.

        Модель диапазона (HIGH-1, ревью 2026-07-11): пакет описывает
        revisions [first_revision .. envelope_revision]. Непрерывность —
        first_revision не больше _last_revision+1 (между тем, что мы уже
        видели, и тем, что несёт этот пакет, нет пропущенных revision).
        merge() на N листьев (TreeStore._merge_recursive) даёт ОДИН пакет
        с диапазоном [last+1 .. last+N] — воспринимается как непрерывный
        ЦЕЛИКОМ. Раньше сравнивался только max(revision) конверта, поэтому
        пакет из 2+ листьев (envelope=last+2) ложно распознавался как
        разрыв — хотя все промежуточные revision содержались В ЭТОМ ЖЕ
        пакете, и дельты (тогда) терялись целиком.

        Известное ограничение (ADR-SS-015, не устранено этим фиксом):
        revision — счётчик ВСЕГО дерева, не per-pattern. Мутации вне
        подписок этого proxy тоже двигают revision невидимо для него — это
        может вызывать resync, которого объективно не требовалось (лишний
        round-trip). Но (в отличие от старого поведения) это больше НЕ
        стоит потери текущего пакета — gap используется ТОЛЬКО как
        опциональный бэкстоп надёжности, никогда не ценой данных.

        _last_revision продвигается до envelope_revision НЕЗАВИСИМО от
        исхода resync (MED-4, ревью 2026-07-11): раньше неудачный resync
        навсегда замораживал _last_revision — каждый следующий пакет снова
        считался разрывом, callbacks блокировались перманентно. Теперь
        прогресс отслеживается по реально доставленным (и уже применённым)
        пакетам; resync — только попытка подтянуть то, что могло потеряться.

        Args:
            first_revision: msg["data"]["first_revision"] (fallback — envelope_revision
                для пакетов от отправителей без этого поля, обратная совместимость).
            envelope_revision: msg["data"]["revision"].
        """
        if self._last_revision is None:
            # Первый пакет с revision — база отсчёта, разрыва не бывает по определению.
            self._last_revision = envelope_revision
            return

        expected = self._last_revision + 1
        gap = first_revision > expected
        self._last_revision = envelope_revision

        if gap:
            # R3c: обнаружение — DEBUG (путь ~4 раза/с на узкой подписке при чужих записях,
            # потери данных обычно нет); WARNING остаётся за исходом «снимок изменил кэш»
            # (см. _classify_gap_outcome).
            self._gap_detected_count += 1
            self._record_metric("state_proxy.gap_detected")
            self._log_debug(
                lambda: (
                    f"StateProxy '{self._process_name}': разрыв revision "
                    f"(ожидалось {expected}, пакет начинается с {first_revision}) — "
                    "запускаю resync (подстраховка; текущий пакет уже применён)"
                )
            )
            patterns = list(dict.fromkeys(self._sub_patterns.values()))
            self._resync(patterns, from_gaps=1)

    #: Потолок журнала защищённых путей на одно окно ресинхронизации.
    #: Журнал — это РАЗНЫЕ пути (не дельты), поэтому потолок бьётся только при
    #: обходе очень широкого поддерева за одно окно (~5 с). Дойдя до него,
    #: гарантию «снимок не затрёт свежее» держать нечем — и мы предпочитаем
    #: НЕ применять снимок вовсе (см. _on_resync_response), а не применить его
    #: наполовину.
    _RESYNC_DIRTY_MAX = 10_000

    def _resync(self, patterns: list[str], *, from_gaps: int = 0) -> None:
        """Ресинк кэша: запросить свежий снапшот поддеревьев по patterns.

        Переиспользует существующий канал state.get_subtree (не заводит
        отдельную команду — ADR-SS-015): передаёт data.paths вместо data.path,
        сервер (handle_state_get_subtree) распознаёт это и строит снимок через
        TreeStore.snapshot(paths).

        ПОЧЕМУ НЕБЛОКИРУЮЩЕ (ADR-SS-022, 2026-08-23). Этот метод вызывается из
        ``on_state_changed``, то есть НА ПРИЁМНОМ ПОТОКЕ процесса: единственный
        ``message_processor`` синхронно диспатчит ``state.changed`` внутри
        ``router.receive()``. Блокирующий ``request()`` отсюда ждал ответа,
        который обязан был разобрать он сам, — то есть гарантированно досиживал
        до таймаута (5 с), и всё это время системная почта процесса не
        разбиралась. Замер на живом стенде 2026-08-23 (9 процессов): вытеснено
        93.7% дельт очереди ``{proc}_state`` (drop_oldest), «опоздавшая» почта
        раз в 5.06 с, ``fps`` доходил до подписчика через 16 минут. Причём петля
        самоусиливающаяся: реже читаешь → больше вытеснений → больше разрывов →
        больше пятисекундных простоев.

        Поэтому запрос уходит через ``router.request_async``: приёмный поток
        возвращается в цикл немедленно, а снимок применяет
        :meth:`_on_resync_response` — тем же приёмным потоком, когда ответ
        реально придёт. Отдельного потока НЕТ намеренно: весь кэш так и остаётся
        собственностью одного потока, лишних локов не появляется.

        ЧТО С ДЕЛЬТАМИ, ПРИШЕДШИМИ ВО ВРЕМЯ РЕСИНХРОНИЗАЦИИ. Они больше не ждут
        ответа: применяются к кэшу и доставляются в callbacks штатным путём
        (инвариант (б)) — раньше их держал заблокированный приёмный поток. Ценой
        этого снимок (сделанный сервером в момент S) может оказаться СТАРШЕ уже
        применённой дельты. Поэтому каждая дельта окна помечает свой путь в
        ``_resync_dirty`` вместе со своей revision, и при применении снимка
        путь с ``revision >= S`` не трогается: живой поток дельт всегда
        побеждает более старый снимок. Обратный случай (дельта старше снимка,
        ``revision < S``) — снимок побеждает, ради него ресинк и затевался.

        Цена названа явно, три штуки:
          1. дельта с ``revision == 0`` (отправитель без revision, default
             ``Delta.revision``) считается СТАРЫМ — снимок её перекроет;
          2. если сервер не вернул revision (не int), сравнивать не с чем —
             защищаются ВСЕ пути окна, снимок применяется только к остальным;
          3. если путей в окне больше ``_RESYNC_DIRTY_MAX``, снимок не
             применяется вовсе (``_resync_overflow_count``) — восстановление
             откладывается до следующего разрыва, но регресса кэша не будет.

        No-op при router=None или пустом patterns (нечего ресинкать). Второй
        вызов, пока ответ первого не пришёл, НЕ шлёт второго запроса: он только
        помечает ``_resync_again_pending`` — догоняющий заход будет ровно один.

        ``from_gaps`` (R3c) — сколько обнаруженных разрывов revision покрывает этот
        ресинк; по исходу они классифицируются (:meth:`_classify_gap_outcome`).
        0 (умолчание) — ресинк не от разрыва (например ``RemoteStateProxy.on_reconnected``),
        счётчики классификации он не трогает.
        """
        if self._router is None or not patterns:
            return

        if self._resync_inflight_id is not None:
            # Ресинк уже в полёте. Параллельный второй запрос не ускорил бы
            # сходимость (снимок строится по тому же дереву), но удвоил бы
            # трафик и дал бы два снимка, применяемых в неизвестном порядке.
            self._resync_coalesced_count += 1
            self._resync_again_pending = True
            self._resync_again_gaps += from_gaps
            self._record_metric("state_proxy.resync_coalesced")
            self._log_debug(
                f"StateProxy '{self._process_name}': ресинк уже идёт "
                f"(id={self._resync_inflight_id}) — новый запрос не шлю, "
                f"догоняющий заход помечен (совмещено={self._resync_coalesced_count})"
            )
            return

        request_id = str(uuid.uuid4())
        msg = {
            "type": "command",
            "sender": self._process_name,
            "targets": [self._server_target],
            "command": "state.get_subtree",
            "data": {"paths": patterns, "request_id": request_id},
        }

        request_async = getattr(self._router, "request_async", None)
        if not callable(request_async):
            # Роутер без неблокирующего запроса (тестовые дубли IRouter, у
            # которых send() сам по себе request-reply) — прежний синхронный
            # путь. Приёмного потока у таких роутеров нет, блокировать нечего.
            self._resync_blocking_fallback(patterns, msg, from_gaps)
            return

        # Порядок важен: помечаем «идёт» ДО отправки. Отправка может провалиться
        # и позвать колбэк синхронно, ещё изнутри request_async — колбэк обязан
        # застать флаг взведённым, иначе снимет чужой (следующий) ресинк.
        self._resync_inflight_id = request_id
        # R3c: происхождение пишется РЯДОМ с флагом «идёт» и по той же причине — синхронный
        # колбэк (провал отправки) обязан застать его уже записанным.
        self._resync_from_gaps = from_gaps
        self._resync_patterns = list(patterns)
        self._resync_dirty.clear()
        self._resync_dirty_deletes.clear()
        self._resync_dirty_overflow = False
        self._resync_again_pending = False
        self._resync_again_gaps = 0
        self._resync_started_count += 1
        self._record_metric("state_proxy.resync_started")
        try:
            request_async(
                msg,
                on_response=self._on_resync_response,
                timeout=self._SYNC_REQUEST_TIMEOUT,
                correlation_id=request_id,
            )
        except Exception as exc:
            self._resync_inflight_id = None
            self._resync_patterns = []
            # Колбэка не будет вообще: исход известен сейчас. Значение берём из поля, а не из
            # аргумента: если колбэк успел отработать синхронно, он уже обнулил его.
            uncovered, self._resync_from_gaps = self._resync_from_gaps, 0
            self._classify_gap_outcome(uncovered, "unclassified")
            self._log_error(f"StateProxy '{self._process_name}': ресинк не отправлен: {exc}")

    def _resync_blocking_fallback(self, patterns: list[str], msg: dict, from_gaps: int = 0) -> None:
        """Старый синхронный ресинк — для роутеров без ``request_async``.

        Такие роутеры (тестовые дубли ``InMemoryRouter``/``MockRouter``/
        ``_RelayRouter``, а также любой сторонний ``IRouter``) исполняют запрос
        прямо в вызове send()/request(), приёмного потока у них нет вовсе — и
        блокировать здесь нечего. Держится ради обратной совместимости
        контракта ``IRouter``: он не обязывает никого иметь ``request_async``.

        ``from_gaps`` — как у :meth:`_resync`: сколько разрывов покрывает этот ресинк
        (здесь окна и совмещения нет по построению, поэтому классификация одна).
        """
        response = self._send_sync(msg)
        if response is None or response.get("status") != "ok":
            self._resync_failed_count += 1
            self._log_warning(f"StateProxy '{self._process_name}': resync не удался: {response}")
            self._classify_gap_outcome(from_gaps, "unclassified")
            return

        snapshot = response.get("value", {})
        revision = response.get("revision")
        changed = self._apply_resync_snapshot(patterns, snapshot if isinstance(snapshot, dict) else {})
        self._classify_snapshot_outcome(from_gaps, isinstance(snapshot, dict), changed)
        self._advance_revision_after_resync(revision)
        self._resync_completed_count += 1
        self._log_debug(f"StateProxy '{self._process_name}': resync выполнен, revision={revision}")

    def _on_resync_response(self, envelope: dict) -> None:
        """Применить снимок ресинхронизации. Зовётся ПРИЁМНЫМ потоком из receive().

        Ровно один вызов на один ресинк — гарантию держит RouterManager
        (``_take_pending`` снимает слот под локом): ответ, таймаут и провал
        отправки взаимоисключающи.

        Порядок операций здесь и есть ответ на вопрос «не теряются ли дельты
        окна»: к этому моменту они УЖЕ в кэше и уже доставлены подписчикам, а
        снимок кладётся поверх только там, где он новее (см. докстринг
        :meth:`_resync`). Ничего не откладывается «на потом» и не переигрывается.

        Args:
            envelope: конверт ответа RouterManager
                (``{"success": bool, "result": {...}}`` или ``{"success": False,
                "error": "timeout"}``).
        """
        patterns = self._resync_patterns
        dirty = dict(self._resync_dirty)
        dirty_deletes = dict(self._resync_dirty_deletes)
        overflow = self._resync_dirty_overflow
        again = self._resync_again_pending
        from_gaps = self._resync_from_gaps
        again_gaps = self._resync_again_gaps

        # Снимаем «идёт» ДО применения: следующий разрыв должен иметь право
        # запустить новый ресинк, а не совместиться с уже завершённым.
        self._resync_inflight_id = None
        self._resync_patterns = []
        self._resync_dirty = {}
        self._resync_dirty_deletes = {}
        self._resync_dirty_overflow = False
        self._resync_again_pending = False
        self._resync_from_gaps = 0
        self._resync_again_gaps = 0

        response = self._unwrap_envelope(envelope)
        if response is None or response.get("status") != "ok":
            # Ответа нет (таймаут/провал отправки/отказ сервера). Кэш не трогаем:
            # он и так живёт потоком дельт, а _last_revision продвигается по
            # реально применённым пакетам (MED-4) — «замораживания» не будет.
            self._resync_failed_count += 1
            self._record_metric("state_proxy.resync_failed")
            self._log_warning(
                f"StateProxy '{self._process_name}': resync не удался: {envelope} "
                f"(всего неудач={self._resync_failed_count}); кэш оставлен как есть, "
                "дельты продолжают применяться штатно"
            )
            # Догоняющего захода при неудаче нет (ранний return — поведение прежнее), поэтому
            # совмещённые разрывы тоже закрываем здесь, иначе они остались бы без исхода.
            self._classify_gap_outcome(from_gaps + again_gaps, "unclassified")
            return

        snapshot = response.get("value", {})
        revision = response.get("revision")

        if overflow:
            self._resync_overflow_count += 1
            self._record_metric("state_proxy.resync_overflow")
            self._log_warning(
                f"StateProxy '{self._process_name}': за окно ресинка изменено больше "
                f"{self._RESYNC_DIRTY_MAX} путей — снимок НЕ применён (иначе часть путей "
                f"откатилась бы к устаревшим значениям); восстановление отложено до "
                f"следующего разрыва (всего переполнений={self._resync_overflow_count})"
            )
            self._classify_gap_outcome(from_gaps, "unclassified")
        else:
            changed = self._apply_resync_snapshot(
                patterns,
                snapshot if isinstance(snapshot, dict) else {},
                protected=self._make_resync_protector(dirty, dirty_deletes, revision),
            )
            self._resync_completed_count += 1
            # Классификация первого ответа — ДО догоняющего захода: тот перезапишет происхождение.
            self._classify_snapshot_outcome(from_gaps, isinstance(snapshot, dict), changed)

        self._advance_revision_after_resync(revision)
        self._log_debug(
            f"StateProxy '{self._process_name}': resync выполнен, revision={revision}, "
            f"защищено путей={len(dirty) + len(dirty_deletes)}"
        )

        if again:
            # Разрыв, случившийся пока снимок был в полёте: один догоняющий заход.
            self._log_debug(f"StateProxy '{self._process_name}': догоняющий ресинк после совмещённого разрыва")
            self._resync(patterns, from_gaps=again_gaps)

    def _advance_revision_after_resync(self, revision: object) -> None:
        """Продвинуть _last_revision по серверной revision снимка, НИКОГДА не назад.

        max(...) — resync не должен ОТКАТЫВАТЬ _last_revision (ревью
        2026-07-11): к моменту ответа он мог уйти вперёд за счёт пакетов,
        доставленных и применённых, пока запрос был в полёте (инвариант (б) —
        они не ждут resync). После перевода ресинка в неблокирующий режим это не
        редкий случай, а НОРМА: окно ожидания теперь целиком открыто для дельт.
        """
        if isinstance(revision, int):
            self._last_revision = max(self._last_revision, revision) if self._last_revision is not None else revision

    def _make_resync_protector(
        self,
        dirty: dict[str, int],
        dirty_deletes: dict[str, int],
        revision: object,
    ) -> Callable[[str], bool]:
        """Построить предикат «этот путь снимку трогать нельзя».

        Защищается путь, изменённый живой дельтой за окно ожидания, ЕСЛИ эта
        дельта не старше снимка (``delta.revision >= revision снимка``). Дельта
        старше — снимок новее, он и должен победить.

        Удаления защищают поддерево: ``TreeStore.delete`` шлёт ОДНУ дельту на
        корень, а кэш держит листья — без защиты префикса снимок вернул бы
        листья снятого писателя (тот же разбор, что в :meth:`_update_cache`).

        Если сервер не вернул revision (не int), сравнивать не с чем: защищаем
        ВСЕ пути окна. Это осознанный перекос в сторону «не откатить живое».
        """
        snapshot_revision = revision if isinstance(revision, int) else None
        self._resync_protected_paths_total += len(dirty) + len(dirty_deletes)

        def _protected(path: str) -> bool:
            rev = dirty.get(path)
            if rev is not None and (snapshot_revision is None or rev >= snapshot_revision):
                return True
            if not dirty_deletes:
                return False
            # Корень удаления/замены — любой префикс пути по границе-точке (и сам путь):
            # O(глубина), а не O(число корней окна).
            prefix = ""
            for seg in path.split("."):
                prefix = f"{prefix}.{seg}" if prefix else seg
                del_rev = dirty_deletes.get(prefix)
                if del_rev is None:
                    continue
                if snapshot_revision is not None and del_rev < snapshot_revision:
                    continue
                return True
            return False

        return _protected

    def _record_resync_dirty(self, deltas: list[Delta]) -> None:
        """Пометить пути, изменённые дельтами, пока снимок ресинка в полёте.

        Зовётся из :meth:`_update_cache` — то есть на ЛЮБОМ пути применения
        дельт, включая GuiStateProxy с его собственным ``on_state_changed``
        (иначе защита работала бы только в базовом прокси, а забыть про неё в
        подклассе было бы нечем поймать).
        """
        for delta in deltas:
            if delta.new_value is MISSING:
                # Удаление адресуется КОРНЕМ поддерева, и защита от снимка тоже:
                # протектор удалений сравнивает по префиксу (см. _make_resync_protector).
                self._mark_resync_dirty(self._resync_dirty_deletes, delta.path, delta.revision)
                continue
            # Запись заменяет поддерево пути (LeafCopy.put снимает старые листья): корень
            # защищается, как удаление. Скаляру корень нужен только если у пути в кэше есть
            # дети (иначе защищать нечего, а журнал растёт вдвое); тогда корень защищает и сам
            # путь, и в ``_resync_dirty`` он не дублируется.
            if isinstance(delta.new_value, dict) or self._cache.has_children(delta.path):
                self._mark_resync_dirty(self._resync_dirty_deletes, delta.path, delta.revision)  # корень записи
                if not isinstance(delta.new_value, dict):
                    continue
            # ЗАПИСЬ помечается ТЕМИ ЖЕ путями, какие реально легли в кэш.
            # Дельта создания поддерева приходит СЛОВАРЁМ, а `_cache_put`
            # раскладывает её в листья: пометить корень значило бы защитить путь,
            # которого в кэше нет, и оставить незащищёнными все листья под ним —
            # старый снимок стёр бы более новое живое значение. Найдено ревью
            # 2026-08-23 (F2), воспроизведение: dict-дельта rev 10 в открытом окне,
            # снимок rev 7 → лист исчезал из кэша либо откатывался 21.3 → 10.0.
            for path in self._expand_leaf_paths(delta.path, delta.new_value):
                self._mark_resync_dirty(self._resync_dirty, path, delta.revision)
                if self._resync_dirty_overflow:
                    return

    @staticmethod
    def _expand_leaf_paths(path: str, value: Any) -> list[str]:
        """Пути, которые ``_cache_put`` реально запишет для этого значения.

        Раскладка одна на двоих с :meth:`_cache_put` (``flatten_leaves``): разъедься они —
        журнал защиты начнёт охранять не то, что лежит в кэше. Пустой словарь листьев
        не даёт — защищать нечего.
        """
        return [leaf for leaf, _ in flatten_leaves(path, value)]

    def _mark_resync_dirty(self, target: dict, path: str, revision: int) -> None:
        """Отметить один путь в журнале защиты, соблюдая потолок ``_RESYNC_DIRTY_MAX``."""
        known = target.get(path)
        if known is None:
            if len(self._resync_dirty) + len(self._resync_dirty_deletes) >= self._RESYNC_DIRTY_MAX:
                self._resync_dirty_overflow = True
                return
            target[path] = revision
        elif revision > known:
            target[path] = revision

    def _apply_resync_snapshot(
        self,
        patterns: list[str],
        snapshot: dict,
        protected: Callable[[str], bool] | None = None,
    ) -> list[str]:
        """Сойти кэш с серверным снимком для путей, попадающих под patterns.

        1. Удаляет из кэша все закэшированные пути, матчащие любой из patterns
           (устаревшие значения — в т.ч. пути, удалённые на сервере и потому
           отсутствующие в свежем снапшоте, должны исчезнуть из кэша).
        2. Заполняет кэш листовыми значениями снапшота по каждому pattern.

        Returns:
            Пути, значение которых снимок ИЗМЕНИЛ (R3c): добавленные, стёртые как
            устаревшие, отличающиеся по значению. Защищённые пути применением не
            затрагиваются и в список не попадают. Сравнение — :meth:`_same_value`.

        Args:
            patterns: glob-паттерны (те же, что переданы в _resync()).
            snapshot: dict, полученный от TreeStore.snapshot(paths=patterns).
            protected: предикат «путь трогать нельзя» — пути, изменённые живыми
                дельтами свежее снимка (см. :meth:`_make_resync_protector`).
                None — снимок применяется целиком (синхронный fallback-путь, где
                окна для дельт нет по построению).
        """
        is_protected = protected if protected is not None else (lambda _path: False)
        pattern_segs_list = [split_pattern(p) for p in patterns]
        stale_keys = [
            path
            for path in self._cache
            if any(match_pattern(segs, tuple(path.split("."))) for segs in pattern_segs_list) and not is_protected(path)
        ]
        before = {key: self._cache[key] for key in stale_keys}
        for key in stale_keys:
            del self._cache[key]

        written: dict[str, Any] = {}
        for pattern in patterns:
            for path, value in iter_matches(snapshot, pattern):
                if not isinstance(value, dict) and not is_protected(path):
                    self._cache[path] = value
                    written[path] = value

        changed = [path for path in before if path not in written]  # стёрты как устаревшие
        for path, value in written.items():
            if path not in before or not self._same_value(before[path], value):
                changed.append(path)  # добавлен либо значение отличается
        return changed

    @staticmethod
    def _same_value(old: Any, new: Any) -> bool:
        """Равенство значения кэша и снимка для классификации (R3c).

        NaN равен NaN (``nan != nan`` дал бы ложное «изменено» на каждом ресинке).
        ``__eq__``, вернувший не-bool (массивы) или бросивший исключение, — «отличается»:
        расхождение лучше показать, чем потерять. NaN ВНУТРИ контейнера тоже «отличается»
        (``[nan] != [nan]``) — рекурсивное сравнение не делается (открытый вопрос задачи).
        """
        if old is new:
            return True
        if isinstance(old, float) and isinstance(new, float) and old != old and new != new:
            return True
        try:
            equal = old == new
        except Exception:
            return False
        if getattr(equal, "ndim", None) == 0:
            return bool(equal)  # numpy-скаляр: ``np.float64(1.0) == np.float64(1.0)`` -> ``np.bool_``
        return equal is True or (isinstance(equal, bool) and equal)

    # -------------------------------------------------------------------
    # Классификация разрывов revision (R3c, ADR-SS-015 «пересмотрено 2026-11-21»)
    # -------------------------------------------------------------------

    #: Не чаще одной строки WARNING «diverged» на экземпляр за этот интервал, секунд.
    _GAP_WARN_INTERVAL_S = 30.0

    def _classify_snapshot_outcome(self, count: int, is_dict: bool, changed: list[str]) -> None:
        """Исход применённого снимка: не dict — unclassified, иначе clean/diverged по ``changed``."""
        if not is_dict:
            self._classify_gap_outcome(count, "unclassified")
        elif changed:
            self._classify_gap_outcome(count, "diverged", changed)
        else:
            self._classify_gap_outcome(count, "clean")

    def _classify_gap_outcome(self, count: int, outcome: str, changed: list[str] | None = None) -> None:
        """Засчитать исход ресинка, начатого ``count`` разрывами revision.

        ``count == 0`` — ресинк не от разрыва: ничего не считается. ``clean`` — снимок
        кэш не изменил, потери точно не было. ``diverged`` — снимок кэш изменил: потеря
        пакета ЛИБО штатное расхождение (дельта в полёте, собственная запись при
        ``exclude_self``, NaN внутри контейнера) — клиент их не различает. ``unclassified`` — применённого
        снимка нет (отказ, таймаут, переполнение, не-dict, shutdown).

        WARNING пишется только для ``diverged`` и не чаще ``_GAP_WARN_INTERVAL_S``.
        Значения путей не печатаются: кэш может держать чувствительное.
        """
        if count <= 0:
            return
        if outcome == "clean":
            self._gap_clean_count += count
            self._record_metric("state_proxy.gap_clean", count)
            self._log_debug(
                lambda: (
                    f"StateProxy '{self._process_name}': после разрыва revision снимок кэш не изменил "
                    f"(разрывов={count}) — потери не было"
                )
            )
        elif outcome == "unclassified":
            self._gap_unclassified_count += count
            self._record_metric("state_proxy.gap_unclassified", count)
            self._log_debug(
                lambda: (
                    f"StateProxy '{self._process_name}': разрыв revision без применённого снимка "
                    f"(разрывов={count}) — исход не классифицирован"
                )
            )
        else:
            self._record_diverged(count, changed or [])

    def _record_diverged(self, count: int, changed: list[str]) -> None:
        """Засчитать ``diverged`` и, если интервал троттлинга прошёл, написать WARNING."""
        self._gap_diverged_count += count
        self._gap_warn_pending += count
        self._record_metric("state_proxy.gap_diverged", count)
        now = time.monotonic()  # в момент вызова, через модуль: тест подменяет часы
        if self._gap_warn_last is not None and now - self._gap_warn_last < self._GAP_WARN_INTERVAL_S:
            self._log_debug(
                lambda: (
                    f"StateProxy '{self._process_name}': после разрыва revision снимок изменил "
                    f"{len(changed)} путей — WARNING подавлен (накоплено {self._gap_warn_pending})"
                )
            )
            return
        accumulated = self._gap_warn_pending
        self._gap_warn_pending = 0
        self._gap_warn_last = now
        names = ", ".join(sorted(changed)[:5])
        self._log_warning(
            f"StateProxy '{self._process_name}': снимок после разрыва revision изменил {len(changed)} путей "
            f"(потеря пакета, дельты в полёте или собственные записи — не различаются); "
            f"пути: {names}; разрывов с прошлой строки: {accumulated}"
        )

    # -------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------

    def _on_shutdown(self) -> bool:
        """Отписать все активные подписки.

        Отправляет state.unsubscribe_all в StateStoreManager и
        очищает локальный реестр callbacks.
        """
        with self._subscription_lock:
            self._subscriptions_closed = True
            keys = list(self._sub_ids)
            self._callbacks.clear()
            self._sub_patterns.clear()
            self._sub_ids.clear()
            self._pattern_sub_id.clear()
            self._pattern_refcount.clear()
            self._sub_id_pattern.clear()
            self._covered_sub_ids.clear()
            self._confirmed_patterns.clear()
            self._confirmed_ids.clear()
        if self._router is not None and keys:
            msg = {
                "type": "command",
                "sender": self._process_name,
                "targets": [self._server_target],
                "command": "state.unsubscribe_all",
                "data": {"subscriber": self._process_name, "sub_ids": keys, "issued_ns": time.perf_counter_ns()},
            }
            self._send(msg)

        # Ресинк в полёте больше некуда применять: подписок нет, кэш очищен.
        # Ответ, если придёт после shutdown, разберётся как «ресинк без окна»
        # (_resync_patterns пуст → снимок применять не к чему).
        self._resync_inflight_id = None
        self._resync_patterns = []
        self._resync_dirty.clear()
        self._resync_dirty_deletes.clear()
        self._resync_again_pending = False
        # R3c: ресинк в полёте оборвался — его разрывы (и совмещённые с ним: догоняющего захода
        # не будет) считаем сразу (unclassified); поздний ответ застанет происхождение 0 и не
        # даст ложного clean по пустым patterns.
        uncovered = self._resync_from_gaps + self._resync_again_gaps
        self._resync_from_gaps = 0
        self._resync_again_gaps = 0
        self._classify_gap_outcome(uncovered, "unclassified")
        self.is_initialized = False
        self._log_debug(f"StateProxy '{self._process_name}': shutdown, все подписки удалены")
        return True

    # -------------------------------------------------------------------
    # Вспомогательные методы (используются в GuiStateProxy)
    # -------------------------------------------------------------------

    def _deserialize_deltas(self, msg: dict) -> list[Delta]:
        """Десериализовать дельты из IPC-сообщения.

        Args:
            msg: IPC-сообщение state.changed.

        Returns:
            Список объектов Delta. Пустой список при ошибке или отсутствии дельт.
        """
        try:
            data = msg.get("data", {})
            raw_deltas = data.get("deltas", [])
            return [Delta.from_dict(d) for d in raw_deltas]
        except Exception as exc:
            self._log_error(f"StateProxy '{self._process_name}': ошибка десериализации дельт: {exc}")
            return []

    def _cache_put(self, path: str, value: Any) -> None:
        """Положить значение в кэш по правилу копии: только листья, dict-дельта заменяет поддерево.

        Инвариант и причины — в :mod:`..core.leaf_copy` (ADR-SS-024 A3); сама
        запись — :meth:`LeafCopy.put`. Пустой словарь листьев не даёт: узел есть,
        значений нет, и старое поддерево он снимает.
        """
        self._cache.put(path, value)

    def _update_cache(self, deltas: list[Delta]) -> None:
        """Обновить кэш на основе списка дельт.

        Правила:
        - delta.new_value is MISSING → удалить path И ВСЁ ПОДДЕРЕВО под ним
        - иначе → записать delta.new_value в кэш

        Почему поддерево, а не точечный ``pop(delta.path)``: кэш держит ЛИСТЬЯ
        (merge порождает по дельте на лист, ключ кэша — полный путь листа), а
        удаление узла приходит ОДНОЙ дельтой на КОРЕНЬ поддерева —
        :meth:`TreeStore.delete` снимает ровно один узел и возвращает одну
        ``Delta`` с ``new_value=MISSING`` на его пути (``core/tree_store.py``).
        Точного совпадения с ключами-листьями тогда не бывает никогда, и
        точечный ``pop`` — молчаливый no-op: кэш продолжает отдавать показания
        писателя, которого в дереве уже нет.

        Граница — точка-разделитель, как в ``TelemetryReadModel._purge_subtree``
        (``telemetry_read_model.py:256``): чистятся ``path`` и ключи с префиксом
        ``path + "."``, а не ``path`` как голая подстрока — иначе удаление
        ``...plugins.capture`` снесло бы и ``...plugins.capture2.fps``.

        Args:
            deltas: список Delta для обновления кэша.
        """
        if self._resync_inflight_id is not None:
            # Окно ресинхронизации открыто: запоминаем, что этот путь только что
            # изменился живой дельтой — снимок не должен его откатить (ADR-SS-022).
            self._record_resync_dirty(deltas)

        for delta in deltas:
            if delta.new_value is MISSING:
                # Удаление узла — вместе с поддеревом (см. докстринг).
                self._cache.drop(delta.path)
            else:
                self._cache_put(delta.path, delta.new_value)

    def _invoke_callbacks(self, deltas: list[Delta]) -> None:
        """Вызвать callbacks, фильтруя дельты по pattern каждой подписки.

        Сервер группирует дельты по subscriber и шлёт одним пакетом —
        пакет содержит ВСЕ дельты, попавшие в любую подписку процесса.
        Здесь мы для каждого callback оставляем только те дельты, чьи path
        матчат pattern его подписки. Если совпадений нет — callback не вызывается.

        Если pattern по какой-то причине не сохранён (legacy путь) —
        вызываем callback со всеми дельтами (старое поведение).

        Args:
            deltas: список Delta из IPC-пакета.
        """
        for sub_id, cbs in list(self._callbacks.items()):
            pattern = self._sub_patterns.get(sub_id)
            if pattern is None:
                # Legacy / locally-only путь без сохранённого pattern — без фильтрации
                matched = deltas
            else:
                matched = self._filter_deltas_by_pattern(deltas, pattern)
                if not matched:
                    continue

            for cb in cbs:
                if self._callbacks.get(sub_id) is not cbs:
                    break
                try:
                    cb(matched)
                except Exception as exc:
                    self._log_error(f"StateProxy '{self._process_name}': ошибка в callback sub_id={sub_id}: {exc}")

    @staticmethod
    def _filter_deltas_by_pattern(deltas: list[Delta], pattern: str) -> list[Delta]:
        """Отфильтровать дельты, чьи path совпадают с glob-паттерном.

        Использует match_pattern из core (тот же матчер, что на сервере),
        чтобы поведение клиента и сервера совпадало.
        """
        pattern_segs = split_pattern(pattern)
        result: list[Delta] = []
        for delta in deltas:
            path_segs = tuple(delta.path.split(".")) if delta.path else ()
            if match_pattern(pattern_segs, path_segs):
                result.append(delta)
        return result

    # -------------------------------------------------------------------
    # IPC-хелперы
    # -------------------------------------------------------------------

    def _send(self, msg: dict) -> None:
        """Отправить IPC-сообщение асинхронно (fire-and-forget).

        При router=None — только логируем (тестовый режим).

        Args:
            msg: IPC-сообщение для отправки.
        """
        if self._router is not None:
            try:
                self._router.send_async(msg, priority="normal")
            except Exception as exc:
                self._log_error(
                    f"StateProxy '{self._process_name}': ошибка отправки команды '{msg.get('command')}': {exc}"
                )
        else:
            self._log_debug(
                f"StateProxy '{self._process_name}': router=None, команда '{msg.get('command')}' не отправлена"
            )

    # Таймаут ожидания ответа для router.request() (ADR-SS-016) — совпадает
    # с дефолтом RouterManager.request(), чтобы поведение не расходилось.
    _SYNC_REQUEST_TIMEOUT = 5.0

    @staticmethod
    def _unwrap_envelope(envelope: object) -> dict | None:
        """Развернуть конверт ответа RouterManager в ответ ОБРАБОТЧИКА.

        Конверт ``reply_to_request``: ``{"success": bool, "result": <ответ
        handler'а>}``. Неуспех/не-dict → None («ответа нет»), это и есть
        fail-open политика вызывающих (см. :meth:`_send_sync`).

        Общий для синхронного (:meth:`_send_sync`) и асинхронного
        (:meth:`_on_resync_response`) путей — иначе два разбора одного конверта
        разъехались бы при первой же правке протокола.
        """
        if not isinstance(envelope, dict) or envelope.get("success") is False:
            return None
        result = envelope.get("result")
        return result if isinstance(result, dict) else envelope

    def _send_sync(self, msg: dict, *, timeout: float | None = None) -> dict | None:
        """Отправить IPC-сообщение синхронно и вернуть ОТВЕТ ОБРАБОТЧИКА.

        ADR-SS-016 (ревью Ф4.9, PLAUSIBLE-6, 2026-07-11): у реального
        RouterManager `send()` — fire-and-forget поверх канала (кладёт
        сообщение в очередь и сразу возвращает статус ДОСТАВКИ в очередь,
        например `{"status": "success", "channel": "ctrl"}`), а НЕ ответ
        обработчика на другом конце. Настоящий request/response с ожиданием
        ответа — отдельный метод `router.request()` (блокирует по
        correlation_id до прихода `type=="response"` или таймаута).

        Поэтому:
          - Если router поддерживает `request()` (реальный RouterManager) —
            используем его и разворачиваем `envelope["result"]` (конверт
            reply_to_request: `{"success": bool, "result": <ответ handler'а>}`).
          - Иначе (router — тестовый дубль, реализующий `send()` КАК
            request-reply напрямую: `InMemoryRouter`/`MockRouter`/
            `_RelayRouter`) — используем `send()` как раньше, обратная
            совместимость всего существующего test suite сохранена.

        Fail-open: таймаут/ошибка транспорта/некорректный ответ → None.
        Вызывающий код (`get`, `get_subtree`, `subscribe`, `_resync`) уже
        трактует None как "ответа нет" и не падает.

        Args:
            msg: IPC-сообщение для отправки.

        Returns:
            dict с ответом обработчика или None.
        """
        if self._router is None:
            return None

        request_fn = getattr(self._router, "request", None)
        if callable(request_fn):
            try:
                envelope = request_fn(msg, timeout=self._SYNC_REQUEST_TIMEOUT if timeout is None else timeout)
            except RouterReentrantRequestError:
                # НЕ fail-open: нарушение контракта — ошибка программиста, а не
                # отказ транспорта. Проглотить его здесь значит превратить
                # ГРОМКИЙ отказ роутера в тихий no-op: вызывающий получит None,
                # прочитает его как «ответа нет» и поедет дальше с пустым
                # снимком. Ровно это показала инъекция INJ-9 при починке 2026-08-23
                # (откат ухода resync с приёмного потока ПРИ живой проверке
                # контракта дал не простой, а молча отключённый resync).
                #
                # Логом здесь не обойтись, и это измерено, а не предположено:
                # за 22-минутный прогон на стенде StateProxy обязан был написать
                # ~260 предупреждений о таймаутах, а в 60 файлах логов нет НИ ОДНОГО
                # упоминания 'StateProxy' (при том что WARNING других источников
                # есть в 17 файлах). Пока эта немота не разобрана, единственный
                # способ сделать отказ заметным — дать исключению пройти:
                # диспетчер роутера ловит его и пишет СВОИМ логгером, который
                # в логах виден.
                raise
            except Exception as exc:
                self._log_error(f"StateProxy '{self._process_name}': ошибка request() '{msg.get('command')}': {exc}")
                return None
            unwrapped = self._unwrap_envelope(envelope)
            if unwrapped is None:
                self._log_warning(
                    f"StateProxy '{self._process_name}': request() '{msg.get('command')}' не получил ответа: {envelope}"
                )
            return unwrapped

        try:
            return self._router.send(msg)
        except Exception as exc:
            self._log_error(
                f"StateProxy '{self._process_name}': ошибка синхронной отправки '{msg.get('command')}': {exc}"
            )
            return None
