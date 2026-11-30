---
name: feedback-sqlite-index-on-missing-column-becomes-literal
description: "SQLite: CREATE INDEX по колонке в двойных кавычках, которой нет в старой таблице, не падает, а индексирует строковый литерал; миграция портит индекс. Index on a missing quoted column silently becomes a string literal"
module: [services/documents, services/sql]
mechanism: [config]
metadata:
  type: feedback
  role: reviewer
---

`CREATE TABLE IF NOT EXISTS` не добавляет колонки в уже существующую таблицу. `CREATE INDEX` по `"newcol"` на старой
таблице при этом не падает: SQLite читает `"newcol"` как строковый литерал. После `ALTER TABLE ADD COLUMN`
`integrity_check` сообщает о строках, отсутствующих в индексе, а запросы по этому индексу возвращают 0 строк.

**Замер (2026-11-27, ревью плана `journal-unified-service`, Task 1.4).** Ревьюер воспроизвёл это на схеме
`Services/documents`: миграция старого файла вердиктов в таком порядке давала испорченный индекс без единой ошибки.

**How to apply:** сначала добавить колонки, потом строить индексы. Тест миграции открывает файл старой схемы, прогоняет
`PRAGMA integrity_check` и читает строки через новый индекс.
