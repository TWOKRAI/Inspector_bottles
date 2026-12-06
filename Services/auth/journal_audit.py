# -*- coding: utf-8 -*-
"""JournalAuditWriter — писатель аудита входа в журнал ``auth_audit``.

Purpose: записать ``AuditEntry`` одной записью журнала ``auth_audit`` (``Services/journal``): поля конверта
из записи аудита, ``data`` из пяти ключей (``entry_id``, ``username``, ``resource``, ``before``, ``after``).
Секреты в ``before``/``after`` не идут в журнал; размер каждой из двух частей ограничен; сбой записи не
бросается наружу, а считается в ``dropped``.

Контракт (``IAuditWriter``):
    writer.log(entry) -> None — не бросает; сбой журнала считается в ``writer.dropped``.

Что писатель НЕ обещает:
- ``log`` не является non-blocking: журнал ``auth_audit`` настроен как ``sync``, поток вызова ждёт запись
  (``Services/journal/journal.py``, путь ``sync``). Старый ``AuditWriter`` ставил запись в очередь.
- JSONL-fallback старого писателя (Auth-007) не перенесён: запись, которую журнал не принял, теряется
  и попадает только в счётчик ``dropped`` и первое предупреждение.
- Метода очистки или удаления нет: ``clear_audit`` старого хранилища на журнал не действует.
- Секрет под ключом без слов ``password``, ``hash``, ``salt``, ``token``, ``secret`` в имени
  (``{"x": "<пароль>"}``) не ловится: убираются только ключи, в имени которых (без учёта регистра) есть эти слова.

Связь ``auth -> journal`` ради одного вызова не заводится: ``journal`` — любой объект с
``record(journal, event, /, **fields) -> int`` (тип ``Any``).
"""

from __future__ import annotations

import json
import re
import threading
from datetime import timezone
from typing import Any

from multiprocess_framework.modules.logger_module import get_std_logger

from .models import AuditEntry

__all__ = ["JournalAuditWriter"]

_JOURNAL = "auth_audit"

#: Ключи, которые не попадают в журнал (подстрока имени, без учёта регистра).
_SECRET_WORDS = ("password", "hash", "salt", "token", "secret")

#: Одна ``\uXXXX``-последовательность в тексте JSON (так ключ ``password`` пишут как ``\u0070assword``).
_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")

#: Потолок символов у ``entry_id``, ``username``, ``resource`` (в ``data`` и в ``summary``).
_IDENTITY_CAP_CHARS = 256

#: Замена строки, которая не разобралась как JSON и содержит слово-секрет.
_REDACTED = "<redacted>"

#: Потолок одной части (``before`` или ``after``): ``len(json.dumps(часть, ensure_ascii=False).encode()) - 2``.
_PART_CAP_BYTES = 3000


def _escaped_len(text: str) -> int:
    """Длина строки по правилу потолка: JSON-экранирование, UTF-8, без внешних кавычек."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass")) - 2


def _cut_to_cap(text: str) -> str:
    """Режет хвост по границе символа, пока ``_escaped_len`` не уложится в ``_PART_CAP_BYTES``."""
    if _escaped_len(text) <= _PART_CAP_BYTES:
        return text
    used = 0
    for index, char in enumerate(text):
        used += _escaped_len(char)
        if used > _PART_CAP_BYTES:
            return text[:index]
    return text  # недостижимо: целая строка не уложилась, а сумма по символам совпадает с длиной


def _clip_identity(value: str | None) -> str | None:
    """``entry_id``/``username``/``resource`` не длиннее ``_IDENTITY_CAP_CHARS`` символов; ``None`` остаётся."""
    return None if value is None else value[:_IDENTITY_CAP_CHARS]


def _strip_secrets(node: Any) -> tuple[Any, bool]:
    """Рекурсивно убирает секретные ключи; возвращает ``(новое значение, убрано ли что-то)``."""
    if isinstance(node, dict):
        removed = False
        result: dict[str, Any] = {}
        for key, value in node.items():
            if isinstance(key, str) and any(word in key.lower() for word in _SECRET_WORDS):
                removed = True
                continue
            clean, inner = _strip_secrets(value)
            removed = removed or inner
            result[key] = clean
        return result, removed
    if isinstance(node, list):
        removed = False
        items: list[Any] = []
        for value in node:
            clean, inner = _strip_secrets(value)
            removed = removed or inner
            items.append(clean)
        return items, removed
    return node, False


def _prepare_part(raw: str | None) -> str | None:
    """``before_json``/``after_json`` -> строка для ``data``: без секретов и в пределах потолка."""
    if raw is None:
        return None
    try:
        cleaned, removed = _strip_secrets(json.loads(raw))
        text = json.dumps(cleaned, ensure_ascii=False) if removed else raw
    except (ValueError, RecursionError):
        lowered = _UNICODE_ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), raw).lower()
        if any(word in lowered for word in _SECRET_WORDS):
            return _REDACTED
        text = raw
    return _cut_to_cap(text)


class JournalAuditWriter:
    """Пишет ``AuditEntry`` в журнал ``auth_audit``; ``log`` не бросает.

    ``log`` блокирует поток вызова на время ``sync``-записи журнала: «non-blocking» писатель не обещает.

    Args:
        journal: любой объект с ``record(journal, event, /, **fields) -> int``.
        logger: объект с ``warning(str)``; ``None`` -> ``get_std_logger(__name__, fallback_name=__name__)``.
    """

    def __init__(self, journal: Any, logger: Any = None) -> None:
        self._journal = journal
        self._logger = logger if logger is not None else get_std_logger(__name__, fallback_name=__name__)
        self._lock = threading.Lock()
        self._dropped = 0
        self._warned = False

    @property
    def dropped(self) -> int:
        """Сколько записей журнал не принял (исключение ``record`` или ``record == 0``)."""
        with self._lock:
            return self._dropped

    def log(self, entry: AuditEntry) -> None:
        """Записать ``entry`` в журнал ``auth_audit``. Не бросает: сбой считается в ``dropped``."""
        try:
            fields = self._fields(entry)
            result = self._journal.record(_JOURNAL, entry.action_type, **fields)
            if result == 0:
                self._note_drop("record вернул 0")
        except Exception as exc:  # noqa: BLE001  # log не бросает: сбой уходит в dropped и одно предупреждение
            self._note_drop(f"{type(exc).__name__} при записи")
        return None

    @staticmethod
    def _fields(entry: AuditEntry) -> dict[str, Any]:
        """Поля ``record`` из записи аудита; наивный ``ts`` считается UTC."""
        moment = entry.ts if entry.ts.tzinfo is not None else entry.ts.replace(tzinfo=timezone.utc)
        username = _clip_identity(entry.username)
        resource = _clip_identity(entry.resource)
        summary = f"{username}: {entry.action_type}"
        if resource:
            summary += f" {resource}"
        return {
            "ts": moment.timestamp(),
            "subject": entry.user_id,
            "subject_kind": "user",
            "op": entry.action_type,
            "summary": summary,
            "reason": entry.comment,
            "data": {
                "entry_id": _clip_identity(entry.entry_id),
                "username": username,
                "resource": resource,
                "before": _prepare_part(entry.before_json),
                "after": _prepare_part(entry.after_json),
            },
        }

    def _note_drop(self, cause: str) -> None:
        """``dropped`` +1; первый сбой за время жизни писателя — одно предупреждение без значений записи."""
        with self._lock:
            self._dropped += 1
            first = not self._warned
            self._warned = True
        if first:
            try:
                self._logger.warning(f"auth_audit: запись аудита потеряна ({cause}); счёт дальше в dropped")
            except Exception:  # noqa: BLE001  # сам logger сломан: сказать больше некому, log не бросает
                pass
