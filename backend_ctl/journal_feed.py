# -*- coding: utf-8 -*-
"""journal_feed.py — питатель плоскости ``journal``: опрос ``journal.read`` с курсором.

Push журнала нет, поэтому новые записи добываются опросом: каталог — ``journal op=journals``,
чтение — ``journal op=read`` с ``after``. Обе операции идут через
:func:`backend_ctl.journal_ops.run_journal`, результат кладётся в
:meth:`backend_ctl.events.EventHub.push_plane`. История на старте не проигрывается.

Драйвер зовётся только из потока вызова ``poll_once`` (обычно — поток питателя), никогда из
reader-потока; замок hub'а вокруг этих вызовов не держится.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from backend_ctl.journal_ops import run_journal

_log = logging.getLogger(__name__)

#: Период тактов, сек. Берётся при создании питателя, когда ``interval is None``.
POLL_INTERVAL_SEC = 1.0
#: ``limit`` одной страницы ``journal.read``.
READ_LIMIT = 100
#: Срок одной команды ``journal.read``, сек.
READ_TIMEOUT_SEC = 2.0
#: Сколько ``stop()`` ждёт выхода потока, сек.
STOP_JOIN_SEC = 3.0

#: Страниц на пару за один такт; остаток дочитывается в следующем.
_MAX_PAGES_PER_TICK = 10
_PLANE = "journal"
_THREAD_NAME = "backend-ctl-journal-feed"
_RECORD_KEYS = ("process", "journal", "seq", "ts", "level", "event", "summary", "cursor")

#: Ключ курсора и приёма: ``("process", процесс, журнал)`` или ``("storage", хранилище, журнал)``.
type _CursorKey = tuple[str, Any, str]


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _error_text(page: dict) -> str:
    """``error.code`` страницы, иначе ``reason``, иначе ``error`` ответа."""
    error = page.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    text = code or page.get("reason") or (error if isinstance(error, str) else None)
    return str(text) if text else "bad_page"  # ответ без причины: например, records не список


class JournalFeed:
    """Опрос журналов всех процессов и запись нового в плоскость ``journal``.

    Курсор и признак приёма принадлежат паре (процесс, журнал), у общего хранилища
    (``shared``) — паре (хранилище, журнал); состояние «пара в неуспехе» — паре чтения
    (процесс, журнал).
    """

    def __init__(self, drv: Any, hub: Any, *, interval: float | None = None, catalog_every: int = 30) -> None:
        self._drv = drv
        self._hub = hub
        self._interval = POLL_INTERVAL_SEC if interval is None else interval
        self._catalog_every = max(1, catalog_every)

        self._ticks = 0
        self._have_catalog = False
        self._catalog_failed = False
        self._pairs: list[tuple[str, str, _CursorKey]] = []  # что читать по последнему каталогу
        self._answered: set[str] = set()  # процессы, уже дававшие успешный ответ каталога
        self._known: set[_CursorKey] = set()
        self._intake: set[_CursorKey] = set()  # история ещё дочитывается без записей
        self._cursors: dict[_CursorKey, Any] = {}
        self._failed: set[tuple[str, str]] = set()
        self._lost_reported: set[_CursorKey] = set()  # ``journal_lost`` по текущему курсору уже положен

        self._stopped = threading.Event()
        self._tick_lock = threading.Lock()  # такт из чужого потока не идёт поверх такта своего
        self._thread_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ---- Поток ----

    def start(self) -> None:
        """Запустить поток-демон: такт сразу, дальше раз в ``interval``. Повторный вызов — no-op."""
        with self._thread_lock:
            if self._thread is not None or self._stopped.is_set():
                return
            thread = threading.Thread(target=self._run, name=_THREAD_NAME, daemon=True)
            thread.start()
            self._thread = thread

    def stop(self) -> None:
        """Поднять флаг и подождать поток не дольше :data:`STOP_JOIN_SEC`. Идемпотентен."""
        self._stopped.set()
        with self._thread_lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_JOIN_SEC)

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 — сбой такта не роняет поток
                _log.exception("такт питателя журнала упал")
            self._stopped.wait(self._interval)

    # ---- Такт ----

    def poll_once(self) -> int:
        """Один такт в потоке вызова. Возвращает, сколько записей положено в плоскость."""
        with self._tick_lock:
            if self._stopped.is_set():
                return 0
            self._ticks += 1
            if not self._have_catalog or (self._ticks - 1) % self._catalog_every == 0:
                self._refresh_catalog()
            return sum(self._read_pair(*pair) for pair in self._pairs)

    def _refresh_catalog(self) -> None:
        """Обновить список пар. Отказ свода целиком и исключение оставляют прежний."""
        try:
            reply = run_journal(self._drv, {"op": "journals", "full": True})
            failure = reply.get("error")
        except Exception as exc:  # noqa: BLE001 — каталог не получен, живём по прежнему
            reply, failure = {}, type(exc).__name__
            _log.debug("каталог журналов не получен", exc_info=True)
        if failure is not None:
            if not self._catalog_failed:  # один голос на переход в неуспех
                _log.warning("каталог журналов не получен: %s", failure)
            self._catalog_failed = True
            return
        self._catalog_failed = False
        self._have_catalog = True

        missing = set(reply.get("missing") or ())
        pairs: list[tuple[str, str, _CursorKey]] = []
        taken: set[_CursorKey] = set()  # общие пары, у которых читатель уже назначен
        for process, entry in _dict(reply.get("by_process")).items():
            if process in missing:
                continue
            first_answer = process not in self._answered
            self._answered.add(process)
            storages = _dict(_dict(entry).get("storages"))
            for journal, info in _dict(_dict(entry).get("journals")).items():
                storage = _dict(info).get("storage")
                shared = isinstance(storage, str) and _dict(storages.get(storage)).get("shared") is True
                key: _CursorKey = ("storage", storage, journal) if shared else ("process", process, journal)
                if shared:
                    if key in taken:
                        continue
                    taken.add(key)
                if key not in self._known:
                    self._known.add(key)
                    if first_answer:
                        self._intake.add(key)
                pairs.append((process, journal, key))
        self._pairs = pairs

    def _read_pair(self, process: str, journal: str, key: _CursorKey) -> int:
        """Страницы одной пары до ``has_more`` ложного, не больше :data:`_MAX_PAGES_PER_TICK`.

        Курсор двигается ПОСЛЕ записи в плоскость: сбой записи даёт повтор страницы, а не потерю.
        """
        pushed = 0
        pair = (process, journal)
        for _ in range(_MAX_PAGES_PER_TICK):
            if self._stopped.is_set():
                break
            args = {
                "op": "read",
                "process": process,
                "journal": journal,
                "limit": READ_LIMIT,
                "timeout": READ_TIMEOUT_SEC,
            }
            if cursor := self._cursors.get(key):  # нет курсора или next="" — без ``after``
                args["after"] = cursor
            try:
                page = run_journal(self._drv, args)
                ok = page.get("status") == "ok" and not page.get("error") and isinstance(page.get("records"), list)
                error = None if ok else _error_text(page)
            except Exception as exc:  # noqa: BLE001 — неуспех пары, соседи читаются дальше
                page, error = {}, type(exc).__name__
                _log.debug("journal.read %s/%s бросил", process, journal, exc_info=True)
            if self._stopped.is_set():  # ответ после stop() не разбирается: драйвер уже закрывают
                break

            if error is not None:
                if pair not in self._failed:
                    self._push({"kind": "journal_feed_error", "process": process, "journal": journal, "error": error})
                    self._failed.add(pair)
                    pushed += 1
                break
            self._failed.discard(pair)

            if key not in self._intake:
                # Неподвижный курсор с ``lost`` (рестарт процесса, purge) отдаёт его каждый такт.
                if page.get("lost") and key not in self._lost_reported:
                    self._push({"kind": "journal_lost", "process": process, "journal": journal})
                    self._lost_reported.add(key)
                    pushed += 1
                for record in page["records"]:
                    if isinstance(record, dict):
                        self._push({"kind": "journal_record", **{name: record.get(name) for name in _RECORD_KEYS}})
                        pushed += 1
            self._cursors[key] = page.get("next")
            if (page.get("next") or None) != args.get("after"):  # курсор сдвинулся
                self._lost_reported.discard(key)
            if not page.get("has_more"):
                self._intake.discard(key)
                break
        return pushed

    def _push(self, view: dict) -> None:
        self._hub.push_plane(_PLANE, view)


__all__ = ["JournalFeed", "POLL_INTERVAL_SEC", "READ_LIMIT", "READ_TIMEOUT_SEC", "STOP_JOIN_SEC"]
