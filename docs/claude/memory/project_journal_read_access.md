---
name: project-journal-read-access
description: "Journal reading must depend on the user: configurable access, only admin-developer sees everything — журнал: права чтения по пользователю, роли, доступ"
module: [services/journal, Services/auth]
mechanism: [owner-decision]
metadata:
  type: project
---

Owner, 2026-11-28, verbatim: «в зависимости от пользователя будут доступны разное чтение, то есть будет указываться доступ
чтоб не читать и не лезть во все. только админ-разработчик сможет все видеть. вообщем это гибко настраиваться будет».

Not in the 1.0 plan (checked 2026-11-28: design has no read-access control; `IAuthorVerifier` is a write-side port).

**Why:** operators must not read everything; the access set is configured, not hard-coded.

**How to apply:** design it together with the caller identity (journal tasks 3.1–3.3, after 1.0) — without a verified caller a
role filter only hides things in the GUI. One enforcement point is the journal's own read door (`journal.read`,
`journals()`), reuse the roles of `Services/auth`; direct access to the storage file stays outside the journal.
Related: [[project-journal-gui-actions-and-undo]].
