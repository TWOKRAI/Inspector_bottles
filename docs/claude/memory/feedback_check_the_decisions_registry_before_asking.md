---
name: check-the-decisions-registry-before-asking
description: "Раздел «Вопросы владельцу» в плане отстаёт от реестра решений: перед тем как спросить владельца, читать plans/queue/decisions.md на main. A plan's open-questions section goes stale; grep the decisions registry before asking the owner (вопрос владельцу, уже отвечено, переспросил)"
module: []
mechanism: [spec-scope]
metadata:
  type: feedback
  last-verified: 2026-11-30
---

2026-11-30 полоса «Ф» в итоговом отчёте и в ответе владельцу попросила «да» на вопросы 1–4 плана
device-signal-foundation. Они были отвечены в тот же день: `plans/queue/decisions.md`, решение 32 (п. 8 — вопросы 1–4,
п. 2 — вопрос 5). Раздел вопросов в `plan.md` этого не отражал; поправил координатор.

**Why:** владелец отвечает в разговоре с другой сессией, ответ попадает в реестр, а план правят не всегда. Переспрос
тратит его внимание и выглядит так, будто ответ потерян.

**How to apply:** перед списком вопросов владельцу — `git show main:plans/queue/decisions.md` и поиск по имени плана;
найденный ответ тут же отметить в разделе вопросов плана.
