# -*- coding: utf-8 -*-
"""
KeyedExecutor — исполнитель с порядком по ключу (Task 1.9a, ADR-WRK-005 в DECISIONS.md модуля).

Stability: lite. Клиенты знают только протокол ``OrderedExecutor`` (``worker_module.interfaces``).

Public API:
    - KeyedExecutor — реализация ``OrderedExecutor`` + ``Stoppable``
      (submit / cancel_pending / hold / release / held / request_stop / join_until / shutdown)
    - SYSTEM_STOPPING, EXECUTOR_BUSY, PREEMPTED — коды отказа в поле ``error`` ответа

Purpose (что делает):
    - операции с пересекающимися ключами исполняются строго в порядке подачи;
    - с непересекающимися — параллельно (до ``max_workers`` одновременно);
    - ``key=None`` — «все ключи»: ждёт всех ранее поданных и задерживает всех поданных позже;
    - ``serial=True`` — один рабочий, все операции в порядке подачи;
    - ``submit`` никогда не блокирует: на потолке ``max_pending`` или ``max_pending_per_key`` — отказ
      ``executor_busy``;
    - ``cancel_pending(key)`` снимает ждущие обычные записи ключа, каждой — ``preempted`` (F1k);
    - ``hold()`` / ``release()`` — «приём закрыт» (F1p-R, ADR-WRK-005 «Дополнение (F1p-R)»): ``hold`` снимает
      ждущие обычные записи как ``cancel_pending(None)`` и закрывает приём; пока он закрыт, новая обычная не
      вложенная запись получает ``preempted`` сразу; служебные и вложенные — как раньше;
    - ``submit(..., sticky=<имя>)`` — служебная запись: мимо потолков, ``cancel_pending`` её не снимает,
      новая с тем же именем и равным ключом заменяет ждущую (F1k, ADR-WRK-005 «Дополнение (F1k)»);
    - ``reply`` каждой операции зовётся ровно один раз.

Устройство (D2 брифа T1.9a) — обобщение ``_run_when_child_ready`` (ADR-PMM-024):
    одна общая очередь ``pending`` в порядке подачи + счётчик ``running`` исполняемых ключей +
    флаг ``running_all`` (исполняется операция ``None``). Запись исполнима, если её ключ не
    пересекается с ``running``, нет ``running_all`` и ключ не пересекается с ключами всех более
    ранних записей ``pending``. Рабочий под ``Condition`` берёт первую исполнимую запись —
    дедлока нет (рабочий не ждёт конкретную операцию), голодания нет (запись ждёт только более ранние).

Потоки — только через ``WorkerManager`` (SYSTEM-воркеры ``keyed-<name>-<i>``, создаются один раз
в конструкторе, ``pause_all`` и GUI worker CRUD их не трогают).

Лок исполнителя никогда не держится поверх ``action``, ``reply`` и ``should_reject``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from typing import Any

from ..logger_module import get_std_logger
from .core.thread_config import ThreadConfig
from .types import ExecutionMode, WorkerType

__all__ = ["KeyedExecutor", "SYSTEM_STOPPING", "EXECUTOR_BUSY", "PREEMPTED"]

#: Отказ «исполнитель закрыт / потребитель снимает очередь» (новый dict на каждый ответ).
SYSTEM_STOPPING = "system_stopping"
#: Отказ «очередь на потолке max_pending или max_pending_per_key».
EXECUTOR_BUSY = "executor_busy"
#: Отказ «ждущая запись снята» (``cancel_pending`` или замена служебной с тем же именем).
PREEMPTED = "preempted"

# Состояния записи очереди: переход QUEUED→TAKEN или QUEUED→REJECTED — только под локом.
_QUEUED = 0
_TAKEN = 1
_REJECTED = 2

# Маркер «текущий поток не исполняет операцию этого исполнителя» (thread-local).
_NO_OP = object()

# Период пробуждения рабочего: проверка stop_event от WorkerManager.
_WAIT_S = 0.1


def _refusal(error: str) -> dict[str, Any]:
    return {"success": False, "error": error}


def _label(action: Callable[[], Any]) -> str:
    """Имя операции для логов (``__name__`` замыкания или тип вызываемого)."""
    return getattr(action, "__name__", None) or type(action).__name__


class _Op:
    """Запись очереди. Поля меняются только под локом исполнителя (кроме неизменных)."""

    __slots__ = ("action", "key", "reply", "state", "label", "sticky")

    def __init__(
        self,
        action: Callable[[], Any],
        key: frozenset[str] | None,
        reply: Callable[[Any], None],
        sticky: str | None = None,
    ) -> None:
        self.action = action
        self.key = key
        self.reply = reply
        self.state = _QUEUED
        self.label = _label(action)
        self.sticky = sticky  # имя служебной записи; None — обычная


class KeyedExecutor:
    """Исполнитель с порядком по ключу; реализует ``OrderedExecutor`` и ``Stoppable``.

    Args:
        name: имя исполнителя (имена воркеров ``keyed-<name>-<i>``, имя логгера).
        worker_manager: ``WorkerManager`` процесса — обязателен, потоки только через него.
        max_pending: потолок ЖДУЩИХ операций (исполняемые не считаются); на потолке — ``executor_busy``.
            Служебные записи (``sticky``) в счёт входят, но сами потолком не ограничены.
        max_pending_per_key: потолок ждущих записей на строку ключа (F1k); ``None`` — без потолка.
            Обычная запись отклоняется ``executor_busy``, если хотя бы для одной строки её ключа число
            ждущих записей с этой строкой ``>=`` потолка. Записи ``key=None`` в счёт не входят и не
            ограничены; служебные в счёт входят, но сами не ограничены.
        serial: ``True`` — один рабочий, все операции в порядке подачи (``max_workers`` игнорируется).
        max_workers: число постоянных рабочих при ``serial=False``.
        should_reject: ``() -> bool``; ``True`` — новые ``submit`` и вся очередь получают
            ``system_stopping``. Без защёлки, вне лока; исключение в нём считается ``True``.
        log: логгер; ``None`` → ``multiprocess_framework.worker_module.keyed_executor.<name>``.

    Raises:
        ValueError: ``max_pending``/``max_workers``/``max_pending_per_key`` < 1 или имя воркера занято
            в ``worker_manager``.

    После конструктора исполнитель готов (рабочие запущены), отдельного ``start()`` нет.
    """

    def __init__(
        self,
        name: str,
        *,
        worker_manager: Any,
        max_pending: int = 64,
        serial: bool = False,
        max_workers: int = 4,
        should_reject: Callable[[], bool] | None = None,
        log: logging.Logger | None = None,
        max_pending_per_key: int | None = None,
    ) -> None:
        if worker_manager is None:
            raise ValueError("KeyedExecutor: worker_manager обязателен (потоки только через WorkerManager)")
        if max_pending < 1:
            raise ValueError(f"KeyedExecutor '{name}': max_pending должен быть >= 1, получено {max_pending}")
        if max_pending_per_key is not None and max_pending_per_key < 1:
            # Значение в текст не кладётся (Д1 F1k).
            raise ValueError(f"KeyedExecutor '{name}': max_pending_per_key должен быть >= 1")
        workers = 1 if serial else max_workers
        if workers < 1:
            raise ValueError(f"KeyedExecutor '{name}': max_workers должен быть >= 1, получено {max_workers}")

        self.name = name
        self._max_pending = max_pending
        self._max_pending_per_key = max_pending_per_key
        self._serial = serial
        self._should_reject = should_reject
        # Через logger_module (страж test_std_logger_guard): при поднятом LoggerManager — его каналы,
        # без него — stdlib-логгер с точным именем ниже (его ловит caplog).
        self._log = log or get_std_logger(
            "worker", fallback_name=f"multiprocess_framework.worker_module.keyed_executor.{name}"
        )

        self._cond = threading.Condition(threading.Lock())
        self._pending: deque[_Op] = deque()
        # Строка ключа -> число ЖДУЩИХ записей (обычных и служебных), чей ключ её содержит; key=None не входит.
        # Меняется только под локом: _enqueue_locked / _count_out_locked / _drain_locked (F1k Д1).
        self._pending_per_key: Counter[str] = Counter()
        self._running: Counter[str] = Counter()
        self._running_all = False
        # Вложенные операции, исполняемые на месте (повторный вход), — только для «занято» cancel_pending:
        # при serial=True или родителе None ключ вложенной может лежать вне ключа родителя (ревью F1k р.1 п.1).
        self._nested: Counter[str] = Counter()
        self._nested_all = 0
        self._active: list[_Op] = []  # исполняемые сейчас (рабочими и на месте), для join_until и serial
        self._closed = False
        # «Приём закрыт» (F1p-R): пишут hold/release, читает submit — всё под self._cond, в том же захвате,
        # в котором запись встаёт в очередь или захватывает ключ на месте.
        self._held = False
        self._busy_warned = False  # один WARNING executor_busy на эпизод (до опустевшей очереди)
        self._key_busy_warned = False  # то же для потолка на ключ (свой WARNING)
        self._live_workers = workers
        self._local = threading.local()

        target = self._worker_loop
        for i in range(workers):
            worker_name = f"keyed-{name}-{i}"
            config = ThreadConfig(
                worker_type=WorkerType.SYSTEM,
                restart_on_failure=False,
                execution_mode=ExecutionMode.LOOP,
            )
            if not worker_manager.create_worker(worker_name, target, config, auto_start=True):
                # Уже запущенные рабочие этого исполнителя гасим; несозданные не ждём.
                with self._cond:
                    self._live_workers -= workers - i
                self.request_stop()
                raise ValueError(
                    f"KeyedExecutor '{name}': воркер '{worker_name}' не создан (имя занято в WorkerManager)"
                )

    # ------------------------------------------------------------------
    # OrderedExecutor
    # ------------------------------------------------------------------

    def submit(
        self,
        action: Callable[[], Any],
        key: frozenset[str] | None,
        reply: Callable[[Any], None],
        *,
        inline_if_idle: bool = False,
        sticky: str | None = None,
    ) -> bool:
        """Подать операцию.

        Pre: исполнитель не закрыт и ``should_reject()`` не ``True``; иначе ``reply(system_stopping)``
            сразу на вызывающем потоке, возврат ``False``.
        Post: ``reply`` зовётся ровно один раз — результат ``action``; исключение ``action`` →
            ``{"success": False, "error": "<тип>: <текст>"}``; отказ → ``system_stopping`` / ``executor_busy``
            (потолок ``max_pending`` или ``max_pending_per_key``) / ``preempted`` (ждущая снята
            ``cancel_pending`` или заменена служебной с тем же именем).
            Исключение внутри ``reply`` — ``log.error``, исполнитель живёт.

        Returns:
            ``True`` — поставлено в очередь; ``False`` — ``reply`` уже вызван на вызывающем потоке
            (исполнено на месте или отказ). Никогда не блокирует.

        Повторный вход (вызов из ``action`` этого исполнителя): обычная запись с ключом ⊆ ключа текущей
        операции (при ``serial=True`` — любой) → исполнение на месте как часть родителя; иначе обычная
        постановка. ``action`` не вправе ждать ``reply`` вложенной операции.

        Приём закрыт (``hold``): обычная не вложенная запись → ``reply(preempted)`` на вызывающем потоке вне
        лока, ``False``, без WARNING; флаг читается под локом в том же захвате, что и постановка / захват ключа
        на месте. Отказ ``system_stopping`` (закрыт / ``should_reject``) проверяется раньше флага.

        ``sticky=<имя>`` — служебная запись (F1k Д6): всегда в очередь (``inline_if_idle`` не действует),
        мимо ``max_pending`` и ``max_pending_per_key``, но в счёт обоих входит; ждущая служебная с тем же
        именем и РАВНЫМ ключом снимается (ей ``preempted`` на вызывающем потоке, вне лока, до возврата),
        новая встаёт в хвост; ``cancel_pending`` её не снимает, закрытие и ``should_reject`` — снимают.
        ``BaseException`` из ``reply`` заменённой выходит из ``submit``, хотя новая запись уже принята: она
        в очереди и получит свой ответ; заменённая получила ``preempted`` ровно раз.
        Служебная НИКОГДА не исполняется на месте (F1c Д7, меняет F1k Д6): и поданная из ``action`` того же
        исполнителя, она встаёт в очередь (замена по имени действует, возврат ``True``) — за родителем,
        если её ключ пересекается с его ключом. Поэтому ``action`` не вправе ждать ``reply`` служебной
        записи, поданной из неё же: та встанет за ней в очередь.
        Подача из ``reply`` заменённой — обычная постановка, не повторный вход.
        """
        if key is not None:
            key = frozenset(key)

        if self._reject_requested():
            self._deliver(reply, _refusal(SYSTEM_STOPPING), _label(action))
            return False

        parent: Any = getattr(self._local, "op_key", _NO_OP)
        if (
            sticky is None
            and parent is not _NO_OP
            and (self._serial or parent is None or (key is not None and key <= parent))
        ):
            # Вложенная обычная операция — на месте, часть родителя: очередь не трогаем. Служебная (sticky)
            # сюда не попадает НИКОГДА (F1c Д7): на месте повтор СТОП исполнялся бы раньше конца прерываемой
            # операции; она встаёт в очередь — за родителем.
            # Её ключ может лежать ВНЕ ключа родителя (serial=True — любой; родитель None — любой), поэтому на
            # время исполнения он учтён отдельным счётчиком _nested / _nested_all — его читает только «занято»
            # cancel_pending. Порядок исполнения его не читает: при serial рабочий занят родителем, при родителе
            # None взведён _running_all. _running_all отсюда не трогаем: выход вложенной снял бы флаг родителя.
            with self._cond:
                closed = self._closed
                if not closed:
                    self._mark_nested_locked(key)
            if closed:
                self._deliver(reply, _refusal(SYSTEM_STOPPING), _label(action))
                return False
            try:
                self._execute(action, key, reply, _label(action))
            finally:
                with self._cond:
                    self._unmark_nested_locked(key)
            return False

        op = _Op(action, key, reply, sticky)
        refusal: str | None = None
        warn_busy = False
        warn_key_busy = False
        replaced: list[_Op] = []
        with self._cond:
            if self._closed:
                refusal = SYSTEM_STOPPING
            elif sticky is not None:
                # Служебная: мимо потолков и inline_if_idle; замена ждущей с тем же именем и равным ключом.
                replaced = self._remove_sticky_locked(sticky, key)
                self._enqueue_locked(op)
                self._cond.notify_all()
            elif self._held:
                # Приём закрыт (F1p-R): тот же захват, что постановка ниже, — гонки с hold() нет.
                refusal = PREEMPTED
            elif inline_if_idle and self._idle_for_locked(key):
                # Решение «свободен → на месте» и захват ключа — под одним локом.
                op.state = _TAKEN
                self._mark_running_locked(op)
            elif len(self._pending) >= self._max_pending:
                refusal = EXECUTOR_BUSY
                warn_busy = not self._busy_warned
                self._busy_warned = True
            elif self._key_capped_locked(key):
                refusal = EXECUTOR_BUSY
                warn_key_busy = not self._key_busy_warned
                self._key_busy_warned = True
            else:
                self._enqueue_locked(op)
                self._cond.notify_all()
                return True

        if sticky is not None and refusal is None:
            # Ответ заменённой — вне лока, до возврата submit (Д6 п.2). BaseException из её reply выходит
            # из submit, хотя новая запись уже принята (ревью F1k р.1 п.3).
            self._reject_preempted(replaced)
            return True

        if refusal is not None:
            if warn_busy:
                self._log.warning(
                    "KeyedExecutor '%s': очередь на потолке max_pending=%d — отказ executor_busy (операция '%s'); "
                    "следующий WARNING — после опустевшей очереди",
                    self.name,
                    self._max_pending,
                    op.label,
                )
            if warn_key_busy:
                # Без значения ключа (Д1): ключ может нести имя прибора/данные клиента.
                self._log.warning(
                    "KeyedExecutor '%s': потолок на ключ max_pending_per_key=%d — отказ executor_busy "
                    "(операция '%s'); следующий WARNING — после опустевшей очереди",
                    self.name,
                    self._max_pending_per_key,
                    op.label,
                )
            self._deliver(reply, _refusal(refusal), op.label)
            return False

        # inline_if_idle: ключ захвачен, исполняем на вызывающем потоке.
        try:
            self._execute(action, key, reply, op.label)
        finally:
            with self._cond:
                self._unmark_running_locked(op)
                self._cond.notify_all()
        return False

    def cancel_pending(self, key: frozenset[str] | None) -> tuple[int, bool]:
        """Снять ЖДУЩИЕ обычные записи ключа (F1k Д2, основа правила П-СТОП).

        ``key`` — снимаются обычные записи, чей ключ пересекается с ``key`` (записи ``key=None`` — нет);
        ``None`` — снимаются все обычные, и ``key=None`` тоже. Служебные (``sticky``) не снимаются никогда.
        Исполняемые не прерываются и не ожидаются; ответы снятым идут на вызывающем потоке, их время
        входит в вызов. После ``request_stop`` не бросает.

        Post: к возврату каждой снятой ``reply({"success": False, "error": "preempted"})`` вызван ровно
            один раз — на вызывающем потоке, вне лока, в порядке подачи. Исключение ``reply`` —
            ``log.error``; ``BaseException`` пробрасывается ПОСЛЕ ответа остальным снятым. Подача из
            ``reply`` снятой — обычная постановка, не повторный вход (даже из ``action`` этого исполнителя).

        Returns:
            ``(снято, занято)``. «Занято» для ключа: исполняется запись с пересекающимся ключом (в том
            числе вложенная операция, исполняемая на месте) или запись ``key=None``, ИЛИ ждёт служебная с
            пересекающимся ключом (служебная ``key=None`` не в счёт); для ``None``: исполняется хоть что-то
            ИЛИ ждёт хоть одна служебная.
        """
        if key is not None:
            key = frozenset(key)
        with self._cond:
            dropped, busy = self._cancel_locked(key)
        self._reject_preempted(dropped)
        return len(dropped), busy

    def hold(self) -> tuple[int, bool]:
        """Закрыть приём обычных записей и снять ждущие обычные (F1p-R, правило П-ПАУЗА ред. 2).

        Под одним захватом лока: флаг «приём закрыт», снятие и «занято» ровно как ``cancel_pending(None)``
        (исполняется хоть что-то ИЛИ ждёт служебная). Ответы ``preempted`` снятым — вне лока, на вызывающем
        потоке, в порядке подачи. Идемпотентен; после ``request_stop`` не бросает.

        Returns:
            ``(снято, занято)``.
        """
        with self._cond:
            self._held = True
            dropped, busy = self._cancel_locked(None)
        self._reject_preempted(dropped)
        return len(dropped), busy

    def release(self) -> None:
        """Открыть приём (снять флаг ``hold``). Идемпотентен, очередь не трогает."""
        with self._cond:
            self._held = False

    @property
    def held(self) -> bool:
        """Приём закрыт ``hold()`` и не открыт ``release()``."""
        with self._cond:
            return self._held

    # ------------------------------------------------------------------
    # Stoppable
    # ------------------------------------------------------------------

    def request_stop(self) -> None:
        """Фаза 1: закрыть приём и снять очередь (каждой снятой — ``system_stopping``). Идемпотентен, не блокирует."""
        with self._cond:
            self._closed = True
            dropped = self._drain_locked()
            self._cond.notify_all()
        self._reject_all(dropped)

    def join_until(self, deadline: float) -> bool:
        """Фаза 2: ждать текущие операции и выход рабочих до ``deadline`` (``time.monotonic()``).

        ``True`` — всё завершилось; иначе ``False`` + WARNING с именами незавершённых операций.
        Без предшествующего ``request_stop`` рабочие не выходят — вернётся ``False`` к сроку.
        """
        with self._cond:
            while self._live_workers > 0 or self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(min(remaining, _WAIT_S))
            else:
                return True
            stuck = [op.label for op in self._active]
            live = self._live_workers
        self._log.warning(
            "KeyedExecutor '%s': не остановлен к сроку — исполняются %s, живых рабочих %d",
            self.name,
            stuck or "нет операций",
            live,
        )
        return False

    def shutdown(self, deadline: float) -> bool:
        """``request_stop(); return join_until(deadline)``."""
        self.request_stop()
        return self.join_until(deadline)

    # ------------------------------------------------------------------
    # Рабочий
    # ------------------------------------------------------------------

    def _worker_loop(self, stop_event: threading.Event, pause_event: threading.Event) -> None:
        """Цель воркера ``WorkerManager``: брать исполнимые записи до закрытия.

        ``pause_event`` не используется: SYSTEM-воркер, ``pause_all`` его не ставит на паузу.
        Взведённый ``stop_event`` (``stop_all_workers``) → ``request_stop()`` всего исполнителя:
        очередь получает ``system_stopping``, а не остаётся без ответа.
        """
        try:
            while True:
                with self._cond:
                    if not (self._closed or stop_event.is_set() or self._has_runnable_locked()):
                        self._cond.wait(_WAIT_S)
                    if self._closed:
                        return
                    stopping = stop_event.is_set()
                    has_pending = bool(self._pending)
                    runnable = self._has_runnable_locked()
                if stopping:
                    self.request_stop()
                    return
                if not has_pending:
                    continue

                # should_reject — вне лока, на каждом пробуждении при непустой очереди (раз в _WAIT_S,
                # даже если ничего не исполнимо: ждущие за занятым ключом снимаются, не дожидаясь его).
                # Ревью р.1 п.2.
                if self._reject_requested():
                    with self._cond:
                        dropped = self._drain_locked()
                    self._reject_all(dropped)
                    continue
                if not runnable:
                    continue

                with self._cond:
                    op = self._take_runnable_locked()
                if op is None:
                    continue  # запись взял другой рабочий
                try:
                    self._execute(op.action, op.key, op.reply, op.label)
                finally:
                    with self._cond:
                        self._unmark_running_locked(op)
                        self._cond.notify_all()
        except Exception:  # noqa: BLE001 — рабочий не должен падать молча
            self._log.error("KeyedExecutor '%s': рабочий упал", self.name, exc_info=True)
        finally:
            try:
                with self._cond:
                    abnormal = not self._closed
                if abnormal:
                    # Рабочий ушёл не по закрытию (исключение, в том числе BaseException из action):
                    # закрыть исполнитель, иначе очередь осталась бы без ответа и без рабочего.
                    # До снятия счётчика живых: join_until == True гарантирует, что исполнитель закрыт.
                    self._log.error("KeyedExecutor '%s': рабочий вышел не по закрытию — исполнитель закрыт", self.name)
                    self.request_stop()
            finally:
                # Счётчик живых снимается всегда, даже если reply ждущей бросил BaseException
                # при снятии очереди (ревью р.2, мелочь А) — иначе join_until ждал бы до срока.
                with self._cond:
                    self._live_workers -= 1
                    self._cond.notify_all()

    # ------------------------------------------------------------------
    # Исполнение и ответ (вне лока)
    # ------------------------------------------------------------------

    def _execute(
        self,
        action: Callable[[], Any],
        key: frozenset[str] | None,
        reply: Callable[[Any], None],
        label: str,
    ) -> None:
        """Исполнить ``action`` и ровно раз позвать ``reply``. Ключ на время ``action`` — в thread-local
        (правило повторного входа); сохранение/восстановление — на случай вложенности."""
        saved = getattr(self._local, "op_key", _NO_OP)
        self._local.op_key = key
        try:
            result = action()
        except Exception as exc:  # noqa: BLE001 — исключение операции превращается в отказ
            self._log.error("KeyedExecutor '%s': операция '%s' упала: %s", self.name, label, exc, exc_info=True)
            result = _refusal(f"{type(exc).__name__}: {exc}")
        except BaseException as exc:
            # SystemExit / KeyboardInterrupt / GeneratorExit: ответ всё равно ровно один,
            # затем исключение идёт дальше (рабочий выходит, исполнитель закрывается —
            # см. finally в _worker_loop). Ревью р.1 п.1.
            self._local.op_key = saved
            self._log.error("KeyedExecutor '%s': операция '%s' прервана %s", self.name, label, type(exc).__name__)
            self._deliver(reply, _refusal(f"{type(exc).__name__}: {exc}"), label)
            raise
        finally:
            self._local.op_key = saved
        self._deliver(reply, result, label)

    def _deliver(self, reply: Callable[[Any], None], payload: Any, label: str) -> None:
        try:
            reply(payload)
        except Exception:  # noqa: BLE001 — исключение в reply не валит рабочего/вызывающего
            self._log.error(
                "KeyedExecutor '%s': reply операции '%s' бросил исключение", self.name, label, exc_info=True
            )

    def _reject_all(self, ops: list[_Op], error: str = SYSTEM_STOPPING) -> None:
        """Отказ ``error`` (``system_stopping`` / ``preempted``) КАЖДОЙ снятой записи — ровно раз, даже если
        чей-то ``reply`` бросил ``BaseException``: записи уже вне очереди, другого ответа у них не будет.
        Первая ``BaseException`` пробрасывается после цикла (``Exception`` логирует ``_deliver``).
        Ревью ветки, п.1."""
        first: BaseException | None = None
        for op in ops:
            try:
                self._deliver(op.reply, _refusal(error), op.label)
            except BaseException as exc:
                self._log.error(
                    "KeyedExecutor '%s': reply операции '%s' бросил %s при снятии очереди",
                    self.name,
                    op.label,
                    type(exc).__name__,
                )
                if first is None:
                    first = exc
        if first is not None:
            raise first

    def _reject_preempted(self, ops: list[_Op]) -> None:
        """``preempted`` снятым — вне лока, на вызывающем потоке (``cancel_pending``, замена служебной).

        На время ответов поток считается «вне операции» (thread-local сброшен): подача из ``reply`` снятой —
        обычная постановка, а не повторный вход на месте, даже когда вызов сделан из ``action`` этого
        исполнителя (ревью F1k р.1 п.5). Инвариант ``_reject_all`` при ``BaseException`` сохранён.
        """
        if not ops:
            return
        saved = getattr(self._local, "op_key", _NO_OP)
        self._local.op_key = _NO_OP
        try:
            self._reject_all(ops, PREEMPTED)
        finally:
            self._local.op_key = saved

    def _reject_requested(self) -> bool:
        """``should_reject()`` вне лока; исключение в нём → ``log.error`` и ``True``."""
        if self._should_reject is None:
            return False
        try:
            return bool(self._should_reject())
        except Exception:  # noqa: BLE001
            self._log.error(
                "KeyedExecutor '%s': should_reject бросил исключение — считаю True", self.name, exc_info=True
            )
            return True

    # ------------------------------------------------------------------
    # Состояние (только под self._cond)
    # ------------------------------------------------------------------

    def _cancel_locked(self, key: frozenset[str] | None) -> tuple[list[_Op], bool]:
        """Тело ``cancel_pending`` под локом: снять ждущие обычные записи ключа, вернуть ``(снятые, занято)``."""
        kept: list[_Op] = []
        dropped: list[_Op] = []
        for op in self._pending:
            if op.sticky is None and (key is None or (op.key is not None and not op.key.isdisjoint(key))):
                op.state = _REJECTED
                self._count_out_locked(op)
                dropped.append(op)
            else:
                kept.append(op)
        if dropped:
            self._pending.clear()
            self._pending.extend(kept)
        if not self._pending:
            self._reset_busy_warned_locked()
        # Снятая могла держать более поздние записи того же ключа — рабочие перепроверяют.
        self._cond.notify_all()
        return dropped, self._busy_for_locked(key)

    def _drain_locked(self) -> list[_Op]:
        dropped = list(self._pending)
        self._pending.clear()
        self._pending_per_key.clear()  # очередь пуста — ждущих ни на одном ключе (F1k Д1)
        for op in dropped:
            op.state = _REJECTED
        self._reset_busy_warned_locked()
        return dropped

    def _reset_busy_warned_locked(self) -> None:
        """Очередь опустела — эпизоды executor_busy (общий и по ключу) окончены."""
        self._busy_warned = False
        self._key_busy_warned = False

    def _enqueue_locked(self, op: _Op) -> None:
        """Единственный вход записи в ``_pending``: хвост очереди + счётчик ждущих по ключу."""
        self._pending.append(op)
        if op.key is not None:
            self._pending_per_key.update(op.key)

    def _count_out_locked(self, op: _Op) -> None:
        """Запись покинула ``_pending`` (взята, снята, заменена): снять её со счётчика ждущих по ключу.

        Удаление записи из самой ``_pending`` — на вызывающем (у каждого места свой способ).
        """
        if op.key is None:
            return
        for k in op.key:
            left = self._pending_per_key[k] - 1
            if left > 0:
                self._pending_per_key[k] = left
            else:
                self._pending_per_key.pop(k, None)

    def _key_capped_locked(self, key: frozenset[str] | None) -> bool:
        """Обычная запись ``key`` упирается в потолок на ключ (``key=None`` и потолок ``None`` — никогда)."""
        cap = self._max_pending_per_key
        if cap is None or key is None:
            return False
        return any(self._pending_per_key[k] >= cap for k in key)

    def _remove_sticky_locked(self, sticky: str, key: frozenset[str] | None) -> list[_Op]:
        """Снять из ``_pending`` ждущие служебные с тем же именем и РАВНЫМ ключом (Д6 п.2).

        По построению такая запись не больше одной; ответ снятым — на вызывающем, вне лока.
        """
        removed = [op for op in self._pending if op.sticky == sticky and op.key == key]
        for op in removed:
            self._pending.remove(op)
            op.state = _REJECTED
            self._count_out_locked(op)
        return removed

    def _busy_for_locked(self, key: frozenset[str] | None) -> bool:
        """«Занято» для ``cancel_pending`` (Д2): исполняемые по ключу или ждущая служебная.

        ``key=None``: исполняется хоть что-то или ждёт хоть одна служебная. Ключ: исполняется запись с
        пересекающимся ключом или запись ``key=None``, или ждёт служебная с пересекающимся ключом
        (служебная ``key=None`` не в счёт).
        """
        if key is None:
            return (
                bool(self._active)
                or self._nested_busy_locked(None)
                or any(op.sticky is not None for op in self._pending)
            )
        if self._key_busy_locked(key) or self._nested_busy_locked(key):
            return True
        return any(op.sticky is not None and op.key is not None and not op.key.isdisjoint(key) for op in self._pending)

    def _nested_busy_locked(self, key: frozenset[str] | None) -> bool:
        """Исполняется ли на месте вложенная операция, занимающая ``key`` (``None`` — любая)."""
        if self._nested_all > 0:
            return True
        if key is None:
            return bool(self._nested)
        return any(k in self._nested for k in key)

    def _mark_nested_locked(self, key: frozenset[str] | None) -> None:
        if key is None:
            self._nested_all += 1
        else:
            self._nested.update(key)

    def _unmark_nested_locked(self, key: frozenset[str] | None) -> None:
        if key is None:
            self._nested_all -= 1
            return
        for k in key:
            left = self._nested[k] - 1
            if left > 0:
                self._nested[k] = left
            else:
                self._nested.pop(k, None)

    def _mark_running_locked(self, op: _Op) -> None:
        self._active.append(op)
        if op.key is None:
            self._running_all = True
        else:
            self._running.update(op.key)

    def _unmark_running_locked(self, op: _Op) -> None:
        self._active.remove(op)
        if op.key is None:
            self._running_all = False
        else:
            self._running.subtract(op.key)
            for k in op.key:
                if self._running[k] <= 0:
                    del self._running[k]

    def _key_busy_locked(self, key: frozenset[str]) -> bool:
        return self._running_all or any(k in self._running for k in key)

    def _idle_for_locked(self, key: frozenset[str] | None) -> bool:
        """Ключ не пересекается ни с исполняемыми, ни с ждущими (serial: ничего не исполняется и не ждёт)."""
        if self._serial or key is None:
            return not self._active and not self._pending
        if self._key_busy_locked(key):
            return False
        for op in self._pending:
            if op.key is None or not op.key.isdisjoint(key):
                return False
        return True

    def _runnable_index_locked(self) -> int:
        """Индекс первой исполнимой записи ``pending`` или -1."""
        if not self._pending:
            return -1
        if self._serial:
            return 0 if not self._active else -1
        if self._running_all:
            return -1
        seen: set[str] = set()
        for idx, op in enumerate(self._pending):
            if op.key is None:
                # None исполнима, только когда ничего не исполняется и впереди никого нет;
                # дальше накопленное множество = «всё» — просмотр окончен.
                return idx if idx == 0 and not self._active else -1
            if not self._key_busy_locked(op.key) and seen.isdisjoint(op.key):
                return idx
            seen.update(op.key)
        return -1

    def _has_runnable_locked(self) -> bool:
        return self._runnable_index_locked() >= 0

    def _take_runnable_locked(self) -> _Op | None:
        idx = self._runnable_index_locked()
        if idx < 0:
            return None
        op = self._pending[idx]
        del self._pending[idx]
        self._count_out_locked(op)
        op.state = _TAKEN
        self._mark_running_locked(op)
        if not self._pending:
            self._reset_busy_warned_locked()  # эпизод executor_busy окончен
        return op
