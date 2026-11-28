---
name: project-journal-gui-actions-and-undo
description: "Journal must later record GUI actions (who, which button, what changed) and allow undo like Ctrl+Z — журнал: действия пользователя в GUI, откат"
module: [services/journal, actions_module, frontend_module]
mechanism: [owner-decision]
metadata:
  type: project
---

Owner, 2026-11-27, verbatim: «кстати запомни чтоб журнал привязать потом к действиям в GUI чтобы во первых смотреть кто
нажимал (какой пользователь, какие кнопки, что изменял и тп) а также возможность отката типо ctrl+Z».

After 1.0 of `Services/journal` (plan `plans/2026-11-27_journal-unified-service/`, direction, not 1.0 scope).

What exists on 2026-11-27 (re-check before use):
- Live Ctrl+Z / Ctrl+Y for project/pipeline edits: snapshot based, `multiprocess_prototype/adapters/dispatch/command_dispatcher.py` `undo()`/`redo()`, bound in `frontend/app.py`.
- Framework `actions_module`: `ActionBus` with `forward_patch_json`/`backward_patch_json`, port `IActionLogWriter`. `frontend/actions/bus_factory.create_action_bus` had no non-test caller.
- `Services/sql/action_log`: treated as FREEZE by the plan decision (design Д9), no mark in code.

**Why:** the owner wants an audit of operator actions and a way to take a change back.

**How to apply:** do not build a second undo stack or a second action log. Lead's proposal (not yet the owner's decision):
the journal stays append-only, an undo is a new reverse action recorded with `ref_seq` to the original; physical device
commands (robot moved, part sorted) are not undoable; the record keeps field, old value, new value; large snapshots stay
in the undo mechanism (journal `data` is capped at 8192 bytes). Related: [[project-priority-engine-first]].
