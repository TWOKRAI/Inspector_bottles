---
name: feedback_full_suite_only_when_branch_is_ready
description: "Полный прогон тестов фреймворка — один раз, когда ветка готова к main; по задаче — только затронутое плюс сторожа репозитория (full framework test run, per-task test scope, machine window)"
module: [process_module]
mechanism: [test-infra]
metadata:
  node_type: memory
  type: feedback
---

Владелец, 2026-11-28: «зачем полный прогон делать? может только то что касается? а когда вся ветка можно и полный запустить».

**Why:** прогон посреди ветки занял 48 минут и окно машины, которое ждали две другие сессии. Для слияния он не засчитывается:
прогон годен только для того дерева, на котором шёл, а ветка после него менялась.

**How to apply:** по задаче — тесты затронутых пакетов и тех, кто их импортирует. Если во фреймворке появился новый импорт —
ещё `multiprocess_framework/modules/tests/test_import_cycles_ratchet.py` (без него цикл не виден,
[[feedback_pytest_import_order_hides_a_cycle]]). Полный прогон — один раз перед `main`, по таблице «Tests before a merge»
в `.claude/CLAUDE.md`; раньше — только по просьбе владельца.

- Новый ключ конфигурации фреймворка → ещё `multiprocess_prototype/backend/tests` (`a8d9f958f`: ключ уронил их тесты).
- Каталог тестов `multiprocess_framework/` — timed (`scripts/machine_gate_timed.txt`): без своего окна гейт молча пропускает
  его («NO WINDOW — skipped»). Ночной прогон так и не состоялся: сначала `machine_gate.sh request` и `wait`.
