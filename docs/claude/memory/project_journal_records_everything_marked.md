---
name: project-journal-records-everything-marked
description: "Journal sees and remembers everything; odd events (unknown command, noise) are recorded with a mark so they can be found and analysed later — журнал видит и помнит всё, помечать, а не отбрасывать"
module: [services/journal, command_module]
mechanism: [owner-decision]
metadata:
  type: project
---

Owner, 2026-11-29, verbatim: «мне кажется записывать и помечать чтобы потом легко найти и проаналзировать. журнал видит и
помнит все чтобы потом можно разобраться». Asked about calls of commands that have no handler.

**Why:** the journal is the tool for finding out later what happened; an event dropped as "noise" cannot be investigated.

**How to apply:** when a design chooses between "do not record" and "record with a mark" (reason code, sender), record with a
mark. Protect the rest with collapse and caps, not by silence: a flood must not evict other records. Plan task: 1.3f in
`plans/2026-11-27_journal-unified-service/` (check whether amendment 85 landed).
