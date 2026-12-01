# -*- coding: utf-8 -*-
"""``DocumentRow`` — SQL-проекция документа.

Форма взята у ``Services/sql/action_log/schema_ext.py``: примитивные колонки плюс один
JSON-текст для произвольной части. Причина та же — ``SchemaBaseMapper`` умеет отображать
только примитивы, а состав полей документа зависит от его рода и в колонки не раскладывается. У аудита это
``origin`` — вход (``""`` у смен командой, иначе ``system``), ``mechanism`` — чем меняли, и ``action``; у вердикта —
изделие и уверенность.

Колонки выбраны по тому, ЧТО спрашивают у документа в инциденте: «какого рода», «когда»,
«кто/что источник», «чем именно» — и по чему из этого нужен индекс.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from multiprocess_framework.modules.data_schema_module import SchemaBase

__all__ = [
    "DocumentRow",
    "JOURNAL_COLUMNS",
    "JOURNAL_INDEXES",
    "from_document_row",
    "journal_column_ddl",
    "payload_dict",
    "to_document_row",
]

#: Потолок сериализации payload. Документ не имеет права стать вторым местом
#: хранения конфигурации — та же граница, что у кольца аудита (_VALUE_CAP=1024),
#: но шире: документ долговечен, и обрезать его агрессивнее журнала бессмысленно.
PAYLOAD_CAP = 8192


class DocumentRow(SchemaBase):
    """Строка таблицы ``documents``.

    Все поля — примитивы, поэтому маппер кладёт их в колонки напрямую.
    """

    class SQLMeta:
        table_name = "documents"
        primary_key = ["doc_id"]
        # ts — единственный индекс, который нужен ретеншену и чтению «свежие первыми».
        # (kind, ts) — чтение одной плоскости за период, самый частый запрос вкладки.
        indexes = [("ts",), ("kind", "ts")]

    doc_id: str
    kind: str
    ts: float
    #: Кто породил документ: имя процесса (аудит) либо линия/пост (вердикт).
    source: str = ""
    #: Короткая человекочитаемая суть — то, что видно в списке без раскрытия payload.
    summary: str = ""
    #: Остальное, как JSON-текст. Пусто → "{}".
    payload_json: str = "{}"


# -- колонки журнала (задача 1.4, «Дополнения поправки 48») -----------------------------------

#: Колонки конверта журнала поверх шести колонок ``DocumentRow``: ``(имя, вид, умолчание)``.
#: Добавляются ``ALTER TABLE documents ADD COLUMN`` по одной, у свежего файла тоже — у свежего и
#: мигрированного файла одна схема. Отображение остальных полей конверта: ``journal`` → ``kind``,
#: ``data`` → ``payload_json``, ``group`` → ``grp``; ``ts``, ``source``, ``summary`` — свои колонки.
#: Файл вердиктов живёт годами: миграция только добавляет, порядок и умолчания здесь — часть формата файла.
JOURNAL_COLUMNS: tuple[tuple[str, str, int | float | str], ...] = (
    ("v", "int", 0),
    ("process", "text", ""),
    ("boot", "text", ""),
    ("seq", "int", 0),
    ("event", "text", ""),
    ("level", "text", ""),
    ("level_no", "int", 0),
    ("repeats", "int", 1),
    ("node", "text", ""),
    ("origin", "text", ""),
    ("author", "text", ""),
    ("author_check", "text", ""),
    ("author_verified", "int", 0),
    ("subject", "text", ""),
    ("subject_kind", "text", ""),
    ("op", "text", ""),
    ("job_id", "text", ""),
    ("ref_seq", "int", 0),
    ("outcome", "text", ""),
    ("reason_code", "text", ""),
    ("reason", "text", ""),
    ("dur_ms", "real", 0.0),
    ("pos", "int", 0),
    ("grp", "text", ""),  # поле конверта ``group``: имя колонки другое, ``GROUP`` — слово SQL
)

#: Индексы журнала. Создаются только после всех ``ADD COLUMN``: индекс по имени колонки, которой
#: ещё нет, SQLite строит по строковому литералу в кавычках — молча и неверно.
JOURNAL_INDEXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ix_documents_kind_pos", ("kind", "pos")),
    ("ix_documents_kind_subject_ts", ("kind", "subject", "ts")),
    ("ix_documents_kind_event_ts", ("kind", "event", "ts")),
    ("ix_documents_kind_job_id", ("kind", "job_id")),
    ("ix_documents_kind_grp_pos", ("kind", "grp", "pos")),
)

# Тип колонки по виду и диалекту. ``postgresql`` не проверен на сервере (Д13); MySQL вне объёма.
_COLUMN_TYPES: Dict[str, Dict[str, str]] = {
    "sqlite": {"int": "INTEGER", "text": "TEXT", "real": "REAL"},
    "postgresql": {"int": "BIGINT", "text": "TEXT", "real": "DOUBLE PRECISION"},
}


def journal_column_ddl(name: str, kind: str, default: int | float | str, dialect: str) -> str:
    """Определение колонки для ``ADD COLUMN``: ``"имя" ТИП NOT NULL DEFAULT умолчание``.

    Умолчание — литерал из ``JOURNAL_COLUMNS`` (не ввод пользователя); строка у всех — пустая.
    """
    types = _COLUMN_TYPES.get(dialect)
    if types is None:
        raise ValueError(f"documents: колонки журнала для диалекта {dialect!r} не заданы")
    literal = "''" if isinstance(default, str) else repr(default)
    if isinstance(default, str) and default:
        raise ValueError("documents: непустое строковое умолчание колонки журнала не предусмотрено")
    return f'"{name}" {types[kind]} NOT NULL DEFAULT {literal}'


def to_document_row(document: Dict[str, Any], doc_id: str) -> DocumentRow:
    """Свернуть документ-dict в строку таблицы.

    Ключи ``kind``/``ts``/``source``/``summary`` уходят в свои колонки, ВСЁ остальное —
    в ``payload_json``. Разделения «известные поля» и «extra» на входе нет намеренно:
    вызывающий не обязан знать раскладку колонок, иначе она стала бы частью контракта
    и любое её изменение ломало бы всех писателей.
    """
    payload = {k: v for k, v in document.items() if k not in ("kind", "ts", "source", "summary")}
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) > PAYLOAD_CAP:
        # Обрезаем ЯВНО и с отметкой: молча усечённый JSON не разобрать обратно,
        # а документ без признака усечения врёт полнотой.
        text = json.dumps(
            {"_truncated": True, "_original_len": len(text), "_head": text[:PAYLOAD_CAP]},
            ensure_ascii=False,
        )
    return DocumentRow(
        doc_id=doc_id,
        kind=str(document["kind"]),
        ts=float(document["ts"]),
        source=str(document.get("source", "")),
        summary=str(document.get("summary", "")),
        payload_json=text,
    )


def from_document_row(row: DocumentRow) -> Dict[str, Any]:
    """Развернуть строку обратно в документ-dict (round-trip к ``to_document_row``).

    Битый ``payload_json`` не роняет чтение: документ отдаётся без payload, но с
    признаком ``_payload_error``. Инцидент разбирают по документам — потерять всю
    страницу из-за одной испорченной строки хуже, чем отдать её неполной.
    """
    payload = payload_dict(row.payload_json)
    return {
        "doc_id": row.doc_id,
        "kind": row.kind,
        "ts": row.ts,
        "source": row.source,
        "summary": row.summary,
        **payload,
    }


def payload_dict(text: Any) -> Dict[str, Any]:
    """Разобрать ``payload_json`` в dict; негодный — dict с признаком ``_payload_error``.

    Одна форма на старом ``query`` и на чтении журнала: ``invalid_json`` — текст не JSON,
    ``not_a_dict`` — JSON не объект; ``_raw`` — первые 200 символов. ``NULL`` (контракт молчит) —
    ``invalid_json`` с пустым ``_raw``.
    """
    if text is None:
        return {"_payload_error": "invalid_json", "_raw": ""}
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return {"_payload_error": "invalid_json", "_raw": str(text)[:200]}
    if not isinstance(payload, dict):
        return {"_payload_error": "not_a_dict", "_raw": str(text)[:200]}
    return payload
