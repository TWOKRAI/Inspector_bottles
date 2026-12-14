# -*- coding: utf-8 -*-
"""subscriptions.py — реестр durable-намерений подписки.

Хранит, на ЧТО driver подписался, чтобы реконнект MCP-сервера мог повторить подписки,
а не потерять их молча. Чистая структура данных БЕЗ транспорта: driver наполняет её
через subscribe-обёртки и экспортирует/загружает при реконнекте (replay).

Выделено из ``driver.py`` (Phase C, C.1). Пути пост-codemod —
``tooling/backend_ctl/subscriptions.py``. Публичное переименование
(``_SubscriptionRegistry`` → ``SubscriptionRegistry``) отложено на codemod — здесь
перенос бит-в-бит.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional


class _SubscriptionRegistry:
    """Реестр durable-намерений подписки (Task 0.3, ежедневная боль №1).

    Хранит, на ЧТО driver подписался (``state.subscribe`` / ``log.tail.subscribe`` /
    ``ui.tap.subscribe``), чтобы при реконнекте MCP-сервера подписки можно было
    повторить, а не потерять молча (события просто переставали приходить — агент
    думал «всё тихо»). Живёт в driver'е.

    Идентичность намерения — ``(command, target, identity)``, где identity = pattern
    (для state) либо subscriber (для log/ui): повторная подписка того же ключа
    перезаписывает, не плодит дубли.
    """

    def __init__(self) -> None:
        self._intents: Dict[tuple, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._requests: dict[tuple, object] = {}
        self._confirmed: dict[tuple, tuple[str, frozenset[str]]] = {}

    @staticmethod
    def _key(command: str, target: str, args: Dict[str, Any]) -> tuple:
        identity = args.get("pattern") or args.get("subscriber") or ""
        return (command, target, identity)

    def begin(self, command, target, args):
        """Отзыв прежнего подтверждения до отправки, включая replay."""
        key = self._key(command, target, args)
        token = object()
        with self._lock:
            self._requests[key] = token
            self._confirmed.pop(key, None)
        return key, token

    def finish(self, request, args, session, planes, *, remember):
        key, token = request
        with self._lock:
            if self._requests.get(key) is not token:
                return
            del self._requests[key]
            if remember:
                self.add(key[0], key[1], args)
            if planes and session and key in self._intents:
                self._confirmed[key] = session, frozenset(planes)

    def invalidate(self, commands=None):
        """Закончить наблюдение. Сохранить намерения для повторной подписки."""
        with self._lock:
            for key in self._requests.keys() | self._confirmed.keys():
                if commands is None or key[0] in commands:
                    self._requests.pop(key, None)
                    self._confirmed.pop(key, None)

    def observing(self, session, plane):
        with self._lock:
            return any(owner == session and plane in planes for owner, planes in self._confirmed.values())

    def add(self, command: str, target: str, args: Dict[str, Any]) -> None:
        """Импорт и регистрация намерения сами по себе не подтверждают доставку."""
        key = self._key(command, target, args)
        with self._lock:
            self._confirmed.pop(key, None)
            self._requests.pop(key, None)
            self._intents[key] = {"command": command, "target": target, "args": dict(args)}

    def remove(self, command: str, target: str, args: Optional[Dict[str, Any]] = None) -> None:
        """Снять указанное намерение и ожидающее подтверждение. Без args снимаются все у цели."""
        with self._lock:
            keys = (
                {self._key(command, target, args)}
                if args is not None
                else {k for k in self._intents.keys() | self._requests.keys() if k[:2] == (command, target)}
            )
            for key in keys:
                self._requests.pop(key, None)
                self._confirmed.pop(key, None)
                self._intents.pop(key, None)

    def remove_by_command(self, command: str) -> None:
        """Снять команду по всем целям, включая ожидающие ответы."""
        with self._lock:
            self.invalidate({command})
            for k in [k for k in self._intents if k[0] == command]:
                del self._intents[k]

    def export(self) -> List[Dict[str, Any]]:
        """При переподключении переносится только запрос."""
        with self._lock:
            return [dict(v, args=dict(v["args"])) for v in self._intents.values()]

    def load(self, intents: List[Dict[str, Any]]) -> None:
        """Загрузить намерения (в новый driver после реконнекта)."""
        for it in intents or []:
            self.add(it["command"], it["target"], it.get("args") or {})


__all__ = ["_SubscriptionRegistry"]
