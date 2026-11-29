---
name: project-run-state-fresh-review-advice-queue
description: "Что осталось от свежего ревью Ф1 run-state — F3 (Task 1.10) и отложенные советы С5–С10; где лежит список / run-state: deferred advice queue after a fresh blind review"
module: [process_manager_module]
mechanism: [spec-scope, review-verdicts]
role: [reviewer]
metadata:
  type: project
  last-verified: 2026-11-15
---

Свежий Opus-ревьюер (слепая фаза + новые углы) нашёл F1–F4 и 10 советов; F1, F2, F4, N3 сделаны в ветке `fix/run-state-phase1-review`, F3 — Task 1.10 (флаг без замка, `RunFlag`). Отложено: С5 (внеочередной heartbeat при смене готовности, Task 3.3 — первой после слияния), С6/С8/С9/С10 (Tasks 3.4–3.7, после 1.0). Полный текст — `plans/2026-10-27_system-run-state/reports/phase1.review-opus-fresh.md` §7; строки очереди — `plans/queue/inbox/2026-11-15_run-state-fresh_{1,2,3}.md`.

**Why:** владелец 2026-11-15: «сделай как лучше и как полагается, лучшая и универсальная архитектура»; два раунда ревью по списку находок пропустили F1–F4, слепой первый проход нашёл их.
**How to apply:** ревью ветки перед слиянием — свежим Opus: сначала вслепую (без прежних отчётов), потом сверка; углы — живость таблицы состояний, порядок замков, отказ каждого внешнего вызова, тесты как доказательство. M2 (негодный `restart_policy` → `not_ready`) оставлен решением лида; сбой оценки на тике в `fault` не переводить без слова владельца.
