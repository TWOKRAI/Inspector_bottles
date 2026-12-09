---
name: feedback-journal-page-must-match-plan
description: "Owner's HTML page of the journal track must match the plan — HTML-страница журнала должна совпадать с планом"
module: [services/journal]
mechanism: [owner-decision]
metadata:
  node_type: memory
  type: feedback
  originSessionId: 91b3f63b-982f-47c2-950e-1e333ec5a52f
  modified: 2026-11-27T17:38:25.827Z
---

Owner, 2026-11-27, verbatim: «главное чтоб потом план с html совпадал».

**Why:** the owner reads the picture, not the plan files; a page built from advice or chat drifts from what will be built.

**How to apply:** the plan (`plans/2026-11-27_journal-unified-service/`, on `main`) is the source;
after every amendment or task status change, rebuild the page's counts, task list and architecture from the plan files and
republish (https://claude.ai/artifact/R9udnDccGGhDF3m67L9K9z). Anything on the page not yet in the plan is labelled so on the
page.
Before editing, compare the published artifact with `docs/diagrams/journal/index.html`: on 2026-12-08 both said "v36"
with different content (the local copy had been edited from v35). `read_file` with `paths: ["index.html"]` saves the
artifact to disk, so one edit script serves both copies. Related: [[project-journal-final-fresh-fable-review]].
