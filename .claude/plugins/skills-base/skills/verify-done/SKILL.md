---
name: verify-done
description: "Verification gate before saying 'done': run the change end to end, not just tests. Use before /dev:ship or any completion claim."
---

# Verification before completion

A task is **not done** because:
- the diff looks right
- type-check passed
- tests are green
- the agent reasoned it through

These are necessary, not sufficient. Verify by running the change end-to-end.

## Required checks (run all that apply)

### 1. Reproduce the original problem

If this was a bug fix:
- Before the fix: did you see the failure mode? (If no, you don't know
  whether you fixed it — you have a hypothesis at best.)
- After the fix: does the exact reproduction case now succeed?

If this was a new feature: did you exercise the **golden path** end-to-end?
Not unit tests of pieces — the user-visible flow.

### 2. Run the affected entry points

- **CLI:** invoke the command(s) the change affects, on a realistic input.
- **Library:** import in a clean Python process, call the public API.
- **Web:** hit the route in a browser or curl. Check status + body, not
  just that the server didn't crash.
- **UI:** click through the actual change in the running app. **PyQt/PySide with qt-mcp** — `qt_batch` (click → wait_for → snapshot) or `qt_screenshot` instead of a manual click.

If you cannot run the entry point in this environment, say so explicitly:
"I cannot verify the UI runs because there is no display server here.
Tests pass, but a human must run the app before this is truly done."
Desktop GUI: try qt-mcp first (when connected) — it works without a human in the loop.

### 3. Edge cases the change should NOT break

- Empty / missing input
- Existing happy path (regression check)
- Concurrent / repeated invocation, if relevant

Pick 2–3 concrete ones, not "various edge cases".

### 4. Side effects on disk / git / state

- Did you create files that should be in `.gitignore`?
- Did you leave temp / debug artifacts?
- Is the git working tree what you expect?

### 5. Architectural sanity (when MCP servers are connected)

- **sentrux installed** → CLI `sentrux check .` on the fresh changes (MCP `check_rules` is a quick signal, not a verdict: the free tier checks only part of the rules). Goal: no new architecture-rule violations (cycles, layer violations). The CLI complains → the verdict is not "done".
- **codegraph connected** → `codegraph_explore` on the changed symbols. Goal: no blast radius missed (no unaccounted call sites).
- **playwright connected AND a web project** → `browser_navigate` to the golden-path URL + `screenshot`. Check visually, not only the HTTP status.
- **qt-mcp connected AND a PyQt/PySide project** → start the app (`/core:infra:run-proto` or equivalent), then:
  - `qt_snapshot` — the widget tree is valid, the new or changed widget is in place.
  - `qt_thread_check` — no cross-thread UI violations.
  - `qt_messages` — no new Qt warnings or errors after the golden-path scenario.
  - `qt_screenshot` — visual evidence for UI changes.
  - `qt_batch` — when a full click-through scenario is needed (click → wait → snapshot → assert).
  - This closes the "cannot check the UI by hand in this environment" gap for desktop projects.
- No MCP servers connected → skip this section (do not block the verdict).

## Output format

```
**Task:** <one line>

**Reproduced original problem:** yes | no | n/a — <evidence>
**Golden path verified:** yes | no — <how exactly>
**Affected entry point exercised:** <command + result>
**Edge cases checked:** <list>
**Side effects:** <git status summary + any artefacts>
**Architectural sanity:** sentrux=ok|fail|n/a, codegraph blast radius=<list|none|n/a>, playwright=<screenshot path|n/a>, qt-mcp=<snapshot ok / thread ok / messages clean | n/a>

**Verdict:** ✅ done | ⚠️ done with caveats <list> | ❌ not done — <blocker>
```

## When to skip this skill

- Pure documentation change with no code path — verify by reading the
  rendered output, not by running.
- One-line typo fix where the change is self-evident.
- Refactor with no behaviour change AND a full passing test suite — say
  so explicitly: "no behaviour change, relying on test suite."

## What this skill is NOT

- Not a replacement for `/dev:test` or `/dev:review` — those run earlier.
- Not a code quality check — that's `/dev:review`.
- Not a permission to skip tests. Tests + verification together.

## Hard rule

If you would have to "trust" that the change works rather than show
evidence — you are not done. Say so, list the missing evidence, and ask
the user to either run the verification or accept the caveat.
