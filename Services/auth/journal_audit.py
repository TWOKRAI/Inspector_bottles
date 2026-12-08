# -*- coding: utf-8 -*-
"""JournalAuditWriter — писатель аудита входа в журнал ``auth_audit``.

Purpose: записать ``AuditEntry`` одной записью журнала ``auth_audit`` (``Services/journal``): поля конверта
из записи аудита, ``data`` из пяти ключей (``entry_id``, ``username``, ``resource``, ``before``, ``after``).
Секреты в ``before``/``after`` не идут в журнал; размер каждой из двух частей ограничен; сбой записи не
бросается наружу: непринятая запись уходит в запасной файл или считается потерянной.

Контракт (``IAuditWriter`` и запасной файл, ``plans/2026-11-27_journal-unified-service/contract/audit_fallback.md``):
    writer.log(entry) -> None — не бросает. Запись, которую журнал не принял (``record`` бросил или вернул 0),
        дописывается в ``fallback_path`` (``writer.deferred``); без пути или при сбое файла — ``writer.dropped``.
    writer.recover() -> int — дописывает отложенное в журнал, отдаёт число принятых; не бросает.
        Писатель сам его не зовёт.

Запасной файл — JSONL: ``{"event": ..., "fields": ...}``, где ``fields`` — тот же словарь, что шёл в ``record``
(только очищенные поля; исходные ``before_json``/``after_json`` туда не попадают). Рядом с ним ``recover``
заводит ``<path>.replaying`` (взятое в разбор) и ``<path>.bad`` (испорченные строки, байт в байт).

Гарантия и остатки запасного файла:
- «Хотя бы раз», не «ровно один раз»: повтор различают по ``data.entry_id``.
- ``flush`` без ``fsync``: при пропаже питания гарантия не держится.
- Файл не защищён: в нём имена, ``before``/``after`` и ``comment`` без чистки; кто может его править, тот может
  внести запись в защищённый журнал.
- Ротации и потолка размера нет.
- Один писатель на путь в одном процессе: два экземпляра или процесса на один файл не поддерживаются.
- Дозапись в ``<path>.bad`` или ``<path>`` не удаётся постоянно — ``<path>.replaying`` остаётся и ``<path>`` не
  разбирается; записи целы.
- ``<path>.replaying`` не читается или не удаляется (на Windows удалить не даёт другой читатель, держащий файл
  открытым): ``<path>`` не разбирается; записи целы. Если не удаляется, принятые строки пишутся в журнал снова
  при каждом ``recover``, а непринятые ещё раз дописываются в ``<path>``.
- ``recover`` синхронный и при занятой базе ждёт на каждой строке: не звать с потока GUI.

Что писатель НЕ обещает:
- ``log`` не является non-blocking: журнал ``auth_audit`` настроен как ``sync``, поток вызова ждёт запись
  (``Services/journal/journal.py``, путь ``sync``). Старый ``AuditWriter`` ставил запись в очередь.
- Без ``fallback_path`` запись, которую журнал не принял, теряется: счётчик ``dropped`` и первое предупреждение.
- Метода очистки или удаления нет: ``clear_audit`` старого хранилища на журнал не действует.
- Секрет под ключом без слов ``password``, ``hash``, ``salt``, ``token``, ``secret`` в имени
  (``{"x": "<пароль>"}``) не ловится: убираются только ключи, в имени которых (без учёта регистра) есть эти слова.

Связь ``auth -> journal`` ради одного вызова не заводится: ``journal`` — любой объект с
``record(journal, event, /, **fields) -> int`` (тип ``Any``).
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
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

#: Потолок ``data`` целиком (``DATA_CAP_BYTES`` в ``Services/journal/interfaces.py``): большее журнал сворачивает.
_DATA_CAP_BYTES = 8192

#: Суффиксы рядом с запасным файлом: взятое в разбор и испорченные строки.
_REPLAY_SUFFIX = ".replaying"
_BAD_SUFFIX = ".bad"


@dataclass
class _Tally:
    """Итог одного ``recover``: сколько принято, сколько испорчено, имя типа последней ошибки файла."""

    accepted: int = 0
    damaged: int = 0
    failure: str | None = None


def _escaped_len(text: str) -> int:
    """Длина строки по правилу потолка: JSON-экранирование, UTF-8, без внешних кавычек."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass")) - 2


def _cut_to_cap(text: str, cap: int = _PART_CAP_BYTES) -> str:
    """Режет хвост по границе символа, пока ``_escaped_len`` не уложится в ``cap``."""
    if _escaped_len(text) <= cap:
        return text
    used = 0
    for index, char in enumerate(text):
        used += _escaped_len(char)
        if used > cap:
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
    repeated = False

    def _note_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # ``dict`` оставляет последний из одинаковых ключей: чистка не увидит секрет в отброшенном значении,
        # а исходная строка его несёт. Поэтому повтор на любом уровне запрещает отдавать исходную строку.
        nonlocal repeated
        result = dict(pairs)
        repeated = repeated or len(result) != len(pairs)
        return result

    try:
        cleaned, removed = _strip_secrets(json.loads(raw, object_pairs_hook=_note_repeats))
        text = json.dumps(cleaned, ensure_ascii=False) if removed or repeated else raw
    except (ValueError, RecursionError):
        lowered = _UNICODE_ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), raw).lower()
        if any(word in lowered for word in _SECRET_WORDS):
            return _REDACTED
        text = raw
    return _cut_to_cap(text)


def _data_len(data: dict[str, Any]) -> int:
    """Размер ``data`` в байтах по правилу потолка."""
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8", "surrogatepass"))


def _fit_data(data: dict[str, Any]) -> None:
    """Режет хвост ``after``, затем ``before``, пока ``data`` не уложится в ``_DATA_CAP_BYTES``.

    Резать нечего (не строки или уже пустые) — ``data`` остаётся как есть.
    """
    for key in ("after", "before"):
        excess = _data_len(data) - _DATA_CAP_BYTES
        part = data.get(key)
        if excess > 0 and isinstance(part, str):
            data[key] = _cut_to_cap(part, max(_escaped_len(part) - excess, 0))


def _append_line(path: str, line: bytes) -> None:
    """Дописывает ``line`` и ``\\n``; оборванный хвост файла сначала закрывается своим ``\\n``. Бросает ``OSError``."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "a+b") as handle:
        if handle.seek(0, os.SEEK_END):
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(line + b"\n")
        handle.flush()


def _parse_line(raw: bytes) -> tuple[str, dict[str, Any]]:
    """Строка запасного файла -> ``(event, fields)``; негодная — исключение."""
    item = json.loads(raw.decode("utf-8"))
    event, fields = item["event"], item["fields"]
    ts = fields["ts"]
    if not isinstance(event, str) or not isinstance(ts, int | float) or isinstance(ts, bool):
        raise ValueError("не та форма строки")
    if not isinstance(fields["data"], dict):
        raise ValueError("не та форма строки")
    return event, fields


class JournalAuditWriter:
    """Пишет ``AuditEntry`` в журнал ``auth_audit``; непринятое — в запасной файл; ``log`` не бросает.

    ``log`` блокирует поток вызова на время ``sync``-записи журнала: «non-blocking» писатель не обещает.

    Замки: ``_lock`` — счётчики и флаги предупреждений; ``_file_lock`` — дозапись (целиком от открытия до
    закрытия) и переименование ``<path>`` в ``<path>.replaying``; ``_recover_lock`` — один ``recover`` за раз
    (``.replaying`` читает и удаляет только он).
    ``record`` и ``logger.warning`` зовутся вне ``_file_lock``. Файл между вызовами открытым не держится
    (Windows не переименует открытый файл).

    Args:
        journal: любой объект с ``record(journal, event, /, **fields) -> int``.
        logger: объект с ``warning(str)``; ``None`` -> ``get_std_logger(__name__, fallback_name=__name__)``.
        fallback_path: путь запасного файла; ``None`` — непринятые записи не сохраняются. Конструктор файлов
            не открывает и не создаёт. Гарантия и остатки — в описании модуля.
            Требования к проводке: путь абсолютный (относительный разрешается от текущего каталога на каждом
            вызове) и НЕ путь файла запасных записей старого ``AuditWriter``: его строки другого формата уйдут в
            ``<path>.bad`` вместе с неочищенными ``before_json``/``after_json``.
    """

    def __init__(self, journal: Any, logger: Any = None, fallback_path: str | os.PathLike[str] | None = None) -> None:
        self._journal = journal
        self._logger = logger if logger is not None else get_std_logger(__name__, fallback_name=__name__)
        self._fallback_path = None if fallback_path is None else os.fspath(fallback_path)
        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._recover_lock = threading.Lock()
        self._dropped = 0
        self._deferred = 0
        self._warned_dropped = False
        self._warned_deferred = False

    @property
    def dropped(self) -> int:
        """Сколько записей потеряно: журнал не принял и запасной файл не взял (или записи не из чего собрать)."""
        with self._lock:
            return self._dropped

    @property
    def deferred(self) -> int:
        """Сколько непринятых записей легло в запасной файл; ``recover`` это число не меняет."""
        with self._lock:
            return self._deferred

    def log(self, entry: AuditEntry) -> None:
        """Записать ``entry`` в журнал ``auth_audit``. Не бросает: исход считается в ``deferred``/``dropped``."""
        try:
            fields = self._fields(entry)
            event = entry.action_type
        except Exception as exc:  # noqa: BLE001  # полей нет — в файл класть нечего (исходные строки не чищены)
            self._note_drop(f"{type(exc).__name__} при записи")
            return None
        try:
            result = self._journal.record(_JOURNAL, event, **fields)
            cause = "record вернул 0" if result == 0 else None
        except Exception as exc:  # noqa: BLE001  # log не бросает: сбой журнала — непринятая запись
            cause = f"{type(exc).__name__} при записи"
        if cause is not None:
            self._keep(event, fields, cause)
        return None

    def recover(self) -> int:
        """Дописать отложенное в журнал; возвращает число принятых записей. Не бросает.

        Сначала остаток ``<path>.replaying`` прошлого запуска, затем сам ``<path>``. Непринятая строка
        возвращается в ``<path>``, испорченная уходит в ``<path>.bad``. Пока идёт один ``recover``, второй
        сразу отдаёт 0. Синхронный: не звать с потока GUI.
        """
        if self._fallback_path is None or not self._recover_lock.acquire(blocking=False):
            return 0
        tally = _Tally()
        try:
            self._recover_files(self._fallback_path, tally)
            # Предупреждения — под _recover_lock: logger, зовущий recover, получит 0, а не рекурсию.
            if tally.damaged:
                self._warn(f"auth_audit: испорченных строк в запасном файле: {tally.damaged}; их место — файл .bad")
            if tally.failure is not None:
                self._warn(
                    f"auth_audit: разбор запасного файла не закончен ({tally.failure}); записи остались в файлах"
                )
        finally:
            self._recover_lock.release()
        return tally.accepted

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

    def _keep(self, event: str, fields: dict[str, Any], cause: str) -> None:
        """Непринятая запись: в запасной файл (``deferred``); нет пути или файл не пишется — ``dropped``."""
        if self._fallback_path is not None:
            try:
                item = {"event": event, "fields": fields}
                line = json.dumps(item, ensure_ascii=False).encode("utf-8", "backslashreplace")
                with self._file_lock:
                    _append_line(self._fallback_path, line)
                self._note_deferred(cause)
                return
            except Exception as exc:  # noqa: BLE001  # log не бросает: файл не взял — запись потеряна
                cause = f"{cause}; запасной файл не записан: {type(exc).__name__}"
        self._note_drop(cause)

    def _recover_files(self, path: str, tally: _Tally) -> None:
        """Разобрать остаток ``.replaying``, затем взять ``path`` и разобрать его."""
        replaying = path + _REPLAY_SUFFIX
        if os.path.exists(replaying) and not self._replay(path, replaying, tally):
            return  # остаток цел: path не берётся, иначе os.replace затёр бы остаток
        try:
            with self._file_lock:
                if not os.path.isfile(path):
                    return
                os.replace(path, replaying)
        except Exception as exc:  # noqa: BLE001  # recover не бросает: path остаётся на месте
            tally.failure = type(exc).__name__
            return
        self._replay(path, replaying, tally)

    def _replay(self, path: str, replaying: str, tally: _Tally) -> bool:
        """Разобрать ``replaying``; ``True`` — все строки пристроены и файл удалён."""
        try:
            with open(replaying, "rb") as handle:
                blob = handle.read()
        except Exception as exc:  # noqa: BLE001  # recover не бросает: файл остаётся как есть
            tally.failure = type(exc).__name__
            return False
        placed = True
        # Байтами и только по \n: оборванная буква портит одну строку, а U+2028 внутри строки JSON её не делит.
        for raw in blob.split(b"\n"):
            if not raw:
                continue
            target = self._replay_line(path, raw, tally)
            if target is None:
                continue
            try:
                with self._file_lock:
                    _append_line(target, raw)
            except Exception as exc:  # noqa: BLE001  # recover не бросает; replaying останется целиком
                tally.failure = type(exc).__name__
                placed = False
        if not placed:
            return False
        try:
            os.remove(replaying)
        except Exception as exc:  # noqa: BLE001  # recover не бросает: следующий вызов повторит остаток
            tally.failure = type(exc).__name__
            return False
        return True

    def _replay_line(self, path: str, raw: bytes, tally: _Tally) -> str | None:
        """Одна строка в журнал: ``None`` — принята, иначе путь файла, куда дописать её исходные байты."""
        try:
            event, fields = _parse_line(raw)
        except Exception:  # noqa: BLE001  # в том числе RecursionError: строка испорчена, соседние разбираются
            tally.damaged += 1
            return path + _BAD_SUFFIX
        try:
            data = fields["data"]
            # Боевой конфиг заменяет ts старше 7 суток временем приёма: исходный момент уходит в data.
            data["ts_original"] = fields["ts"]
            _fit_data(data)
            if self._journal.record(_JOURNAL, event, **fields) == 0:
                return path
        except Exception:  # noqa: BLE001  # непринятая строка возвращается в path
            return path
        tally.accepted += 1
        return None

    def _note_drop(self, cause: str) -> None:
        """``dropped`` +1; первая потеря за время жизни писателя — одно предупреждение без значений записи."""
        with self._lock:
            self._dropped += 1
            first = not self._warned_dropped
            self._warned_dropped = True
        if first:
            self._warn(f"auth_audit: запись аудита потеряна ({cause}); счёт дальше в dropped")

    def _note_deferred(self, cause: str) -> None:
        """``deferred`` +1; первая отложенная запись — одно предупреждение без значений записи."""
        with self._lock:
            self._deferred += 1
            first = not self._warned_deferred
            self._warned_deferred = True
        if first:
            self._warn(f"auth_audit: запись аудита отложена в запасной файл ({cause}); счёт дальше в deferred")

    def _warn(self, message: str) -> None:
        """Одно предупреждение; сломанный logger не мешает вызывающему."""
        try:
            self._logger.warning(message)
        except Exception:  # noqa: BLE001  # сам logger сломан: сказать больше некому
            pass
