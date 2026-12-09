# KnowledgeOS — Project Extensions

Lead file: the main session and the built-in `general-purpose` read it. Agents: `.claude/agents/`, commands: `.claude/commands/`, modes: `.claude/modes/`.
Project context, rules, stack → see root `CLAUDE.md`. Measurements, pilots, history → `docs/claude/LEAD_RULES.md`.

## For any agent without project-rules

Covers the lead too: the main session does not load `project-rules`.
- Every final report has a non-empty "What I left open / unreliable" section; questions that outlive the task go to `docs/claude/OPEN_QUESTIONS.md`.
- Escalate one level up, never sideways, never a guess: junior/docs-writer → developer/tech-writer → teamlead → cto → owner.
- Search with `git grep` or `rg` scoped to paths; never `grep -r` from the repo root (worktrees hold full checkouts).
- One tree, one writer. Stage explicit paths, never `git add -A`; after a commit run `git show --stat HEAD`.
- In a worktree: the main `.venv` + `PYTHONPATH=<worktree root>`; never `uv sync`, never `uv run` without `--no-sync`.
- Never commit or push unless the brief says so.
- Answers to the owner are in Russian.

## Modes (read the right one before starting any task)

| Mode | File | When |
|------|------|------|
| **Dev** | `.claude/modes/dev.md` | Code, tests, review, refactoring, migration, CI, deploy, bugs |
| **Spec** | `.claude/modes/spec.md` | Living product specs in `docs/direction/` |

Unclear which mode → ask the user.

## Test authorship — three roles, three defect classes

Green never means correct on its own. Full text: `docs/claude/LEAD_RULES.md` → «Test authorship».
- Three roles: blind `tester` (acceptance criteria) / author (hazard tests: races, reentrancy, ordering) / `reviewer` (reproduces by running).
- Break-injection on every claimed property: revert each guarantee separately; state the expected failing set BEFORE the run and name it again AFTER the last test is written; a mismatch is a finding.
- A test that can block runs the call in a daemon thread with a join deadline.
- Independent `tester`: every task, once per mechanism, before the code; acceptance only, forbidden paths named; break-inject its file too; its wrong model is a finding.
- No legitimate tester skip: a forced one goes into the plan AND the commit; the task stays unverified.
- A review verdict without a reproduction (input → observed output) is advisory only. Reviewers: no long waits; on a hang skip that check, say so, always issue the verdict.
- Expected values are literals, never derived from the code under test.
- Assert the observable effect, not a spy on an API name.
- A fake-harness suite needs one test that wires the real objects.
- Never write "impossible", "guaranteed" or "cannot" without a reproduction next to it.

## Task launch convention (owner's decision, 2026-08-13 — do not ask before each task)

The owner does not want a "how should I run this one?" round per task. This is the standing
answer; follow it and only speak up when deviating.

| Stage | Who | Notes |
|---|---|---|
| 0. Spec review | `reviewer`, **synchronous, once on the Task text** (DESIGN / FILES / REDS), via `MODE: plan` on one Task file (`reviewer.md`) | before the tester: the tester's acceptance lines must be final. Verdict `APPROVED` / `CHANGES REQUESTED` with a list. Not run for solo-trivial work. Model by class (below). |
| 1. Independent acceptance tests | `tester`, **once per mechanism, before the implementation** | synchronous, from acceptance criteria only, before any implementation of the mechanism exists. Where it runs depends on what the tree holds: a sequential chain where the code is not written yet → the shared tree, forbidden paths named in the brief (a worktree blinds nothing there and costs +19…28k of nested `CLAUDE.md` per agent, Д45); code or a draft of the mechanism already in the tree, or writers working in parallel → a **git worktree at the pre-implementation commit**, so blindness is enforced by the tree. Its tests are expected RED; they are the spec handed to stage 2. |
| 2. Implementation | `developer` (Middle) / `teamlead` (Senior+) | per the threshold rule in the global CLAUDE.md. Sonnet implements any task with a precise DESIGN, threaded ones included once stage 0 ran; `teamlead` keeps design-level concurrency decisions. I keep the spec, the acceptance and the measurements. |
| 3. Break-injection | me for the predictions and the verdict; the mechanical run goes to an agent (owner 2026-10-12, section below) | against **both** test sets — the author's and the tester's. Predictions written before the run. |
| 4. Live stand | me | numbers, not adjectives; `backend_ctl` over reading source. |
| 5. Review | `reviewer`, **every task with code is reviewed before it merges** | synchronous (`run_in_background: false`), findings must carry input → observed output. Model by class (below). Default (owner, 2026-12-09): one review per wave on the combined diff, nothing merges before it — a fresh reviewer costs ~56k context whatever the diff size. A task gets its own review before the next one starts when later tasks build on its design or interfaces: a defect found after them costs rework of all of them. |
| 6. Live defect that is not obvious | `investigator` | instead of digging in the main context; first a Haiku inventory of the run's logs (every directory, every process incarnation, first/last line, time gaps). |
| 7. Mechanical runs and lookups | `haiku` agent (`junior` / `Explore` / `model: "haiku"`) | injection matrix from the lead's predictions, stand number collection, inventories; brief under ~100K context, effort ≥ medium, output pasted. |

- **Model by class, stage 5 — the reviewer is never a lower tier than the author (owner, 2026-12-09).** A weaker reviewer misses what a stronger author got subtly wrong, so the author's model sets the floor:
  - `developer` (Sonnet) or `junior` (Haiku) wrote it → `reviewer` with `model: "sonnet"`; `model: "opus"` when the task is complex: threads, IPC, process lifecycle, or a design later tasks build on.
  - `teamlead`, the lead's own solo work, or any other Opus author → `reviewer` with `model: "opus"`, or `cto` when the task is a phase gate or an architecture decision. Never `sonnet`.
  - A wave review takes the floor of the strongest author in the wave.
  - The branch review before merge and verdicts on live defects: Opus. Repeat rounds go to the same agent via `SendMessage`, so they keep its model.
- **Model by class, stage 0 and plan reviews:** `reviewer` with `model: "sonnet"`. Senior+ stage 0 is under evaluation (owner, 2026-10-26): on the 6 Senior+ tasks the coordinator marks in its queue, run it twice in parallel — `sonnet` and `opus`, same brief; protocol, file names and the decision rule: `docs/reports/2026-10-26_stage0-eval.md` §2–§4. This sentence is removed when the 6th task is scored. History and evidence: `docs/claude/LEAD_RULES.md` → «Task launch convention».
- Never run the tester twice on one mechanism: a second acceptance pass = my injection matrix plus `reviewer`.
- Name the forbidden paths in the tester prompt too; carry its file back into the main tree afterwards.
- Solo (no subagent for stage 2) only for trivial work — 1–3 files, under ~80 lines, no new mechanism — and it must be said out loud. Stages 1, 3 and 5 have no solo variant.

Refinements and history: `docs/claude/LEAD_RULES.md` → «Task launch convention».

## The lead coordinates and controls — it does not execute (owner's decision, 2026-10-12)

The main session keeps its context for decisions, not for work. Delegate when the work would fill that context with output the lead will not need again — a test run, a matrix of runs, a long read, a bulk edit — or when independent parts can run in parallel. A job of a handful of calls the lead does itself: a brief and a summary both lose detail, and a lookup the lead repeats after the agent costs twice.
- Pick the agent by the work: `haiku` (junior, docs-writer, memory-classifier, Explore, web-researcher) for mechanical edits, lookups, greps, format checks, simple docs — never design, review verdicts, blind tests or concurrency; `sonnet` (developer, tester, debugger, tech-writer, spec-writer) for ordinary code, tests, docs; `opus` (teamlead, reviewer, investigator, manager, integrator, ai-judge) for design, concurrency, verdicts — `reviewer`'s model follows the author's tier (above); `cto` = Fable.
- One executor per task (owner, 2026-10-26): the implementer owns its code, the diagnosis of every red against it (it never edits a blind tester's test: a red it judges a wrong test goes to the lead) and the injection patches on its files; re-summon it by agentId instead of adding a `debugger` or a second `developer` on the same files. `debugger` from the start for code no agent of the task wrote; on the author's 3rd iteration, one `debugger` diagnosis, still red → `teamlead`. `tester` and `reviewer` stay independent. If the author's agentId is lost or its spend passed the «Persistent agents» mark, a fresh developer briefed with the author's report file and the diff is the same executor. Rule: `project-rules` §5; reason: `docs/claude/LEAD_RULES.md` → «One executor per task».
- A fix within the solo threshold above (1–3 files, under ~80 lines, no new mechanism) — the lead may do it itself. Larger — hand it to an agent that already holds the context of the topic (re-summon by agentId with `SendMessage`); a new agent only when none fits or the held context would bias the work (tester, round-1 reviewer stay fresh).
- What stays with the lead: the spec and acceptance, the predictions written BEFORE any injection run, reading the verdict against them, merge decisions, the owner's questions. The mechanical run of an injection matrix, a stand measurement or a bulk edit is delegated with the lead's predictions in the prompt; the agent reports observed-versus-predicted in a short table.
- Read agent reports as summaries: the full output lives in the report file the agent writes; the lead opens a file only to check a claim that decides something.
- Keep the agentId table in the handoff; at a boundary prefer `/clear` + handoff over a long main context (`.claude/skills/project-rules/session-boundaries.md`).

## Subagents are background by default

Three Claude Code behaviours sit underneath the rules above, and each one fails **silently** —
nothing errors, the guarantee just stops holding. Rows 1 and 3 are in the docs (code.claude.com
`sub-agents`, checked 2026-10-26); row 2 is a project observation the docs do not describe.

| New default | What it breaks here | What to do |
|---|---|---|
| Subagents run in the **background** unless told otherwise | "Reviewers work synchronously" becomes a wish; the verdict arrives after the turn that needed it | Pass `run_in_background: false` for `reviewer`, `tester`, and any live-run check |
| A finished background agent may **commit, push, and open a draft PR** on its own (observed, not documented) | Commits without `Why:`/`Layer:` trailers, pushes not gated by `/dev:ship`, plan checkboxes out of sync | Say so in the agent's prompt: diagnose and report only, never commit or push. `reviewer` and `investigator` do not write code — that already covers them; `developer`/`teamlead` need it said |
| Nested subagents up to **depth 3** (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`; `1` disables nesting) | Director → Manager → Developer now really nests, so the 2-iteration failure-recovery limit can be spent three levels down without surfacing | Escalation still surfaces to the top on the 3rd iteration — state the limit in the spec handed down, not only at the top level |

`/review` is a fast single-pass PR review; `/code-review` is the multi-agent one and **runs in
the background** — for a verdict this project's rules will accept, drive `reviewer` directly instead.

## Shared machine — one coordinator session gives out load windows (owner, 2026-10-13)

- A **separate** coordinator session (skill `coordinator`) owns `D:\PROJECT_INNOTECH\Inspector_vision\machine.lock`; a lane takes its own window and merge slot from the gate (owner, 2026-10-27): `machine_gate.sh request|wait|release|extend <session> …` (only when it can start NOW) and `merge-begin|merge-end <session> …`. No message for a window, a merge or a report, no «принято»; messages only for a question to the owner, ownership of a file, a finding in foreign code. Details and the start-prompt template — skill `coordinator` §2, §4, §5.
- Every test or stand command (yours and your agents') goes through `bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" [--timed] heavy|medium|light <session> <cmd...>`;
  classes (skill `coordinator` §3): `light` < ~2 min and `medium` ~2–5 min (one module's tests dir) need no window; `heavy` > ~5 min and a timed `medium` (`scripts/machine_gate_timed.txt`) — only in your window; exit 75 = skipped; with `machine.lock` a hook blocks bare pytest / make gate / run_sim_all and other classified commands.
- No `machine.lock` → the gate falls back to `stand.lock`; `scripts/stand_gate` in live mode always takes `stand.lock` itself.

## Tests before a merge into `main` — scoped by the diff (owner, 2026-11-27)

Rebase on `main` first. Pick the row by `git diff --name-only main...<branch>`; two rows match → the lower one; unsure → the last one.

| The diff changes | Run |
|---|---|
| only `*.md` | `scripts/validate.py`; plus any test that reads a changed file (`git grep <file name>` in `test_*.py`) |
| code outside the framework (`Services/`, `Plugins/`, `multiprocess_prototype/`, `apps/`, `scripts/`, `backend_ctl/`) | `validate.py`; the tests of every changed package and of every package that imports a changed module; `multiprocess_prototype/backend/tests`; the outward-looking framework tests (below) |
| any non-`.md` file in `multiprocess_framework/`, or `pyproject.toml`, `uv.lock`, any `conftest.py`, `scripts/validate.py`, `scripts/run_framework_tests.py` | all of the row above, with the full framework suite in place of the outward-looking set |

Outward-looking framework tests import the upper layers or walk the repo, so a change outside the framework can turn them red. Compute the list, do not keep one by hand (run it through the gate; it is `heavy`):

```bash
cd multiprocess_framework/modules && python ../../scripts/run_framework_tests.py $({ git grep -lE '^\s*(from|import) (Services|Plugins|multiprocess_prototype)\b|parents\[[2-9]\]|REPO_ROOT|PROJECT_ROOT|repo_root|_REPO\b' -- '*/test_*.py'; git ls-files 'tests/test_*.py'; } | sort -u)
```

- Every red is named against `plans/queue/defects.md`; a red not in the registry blocks the merge until the coordinator registers it.
- The run is valid for the tree it ran on: compare `git merge-tree --write-tree main <branch>` with the tested tree.
- The merge message says which row was used and the numbers.
- Safety net for what the scope misses: one full framework run on `main` on every day that had merges, when the machine is idle. The coordinator names the lane; no coordinator → the lane that made the last merge. A red goes to the registry.

## ponytail — when the laziness ladder applies

Run `Skill: ponytail` before new code, a new dependency or a speculative "make it generic" ask; skip it for mechanism work, debugging, behaviour-keeping refactors, docs, plans. Project rules always win over ponytail. On demand: `ponytail-review`, `ponytail-audit`, `ponytail-debt`. Boundary: `docs/claude/LEAD_RULES.md` → «ponytail».

## Standing rules — one skill, not twelve copies (since 2026-09-02)

Subagent rules live in `project-rules`; change a rule in the skill, never in an agent. Edit the source in `.claude/plugins/<id>/`, then copy it to the mirror byte for byte.
`claude-kit upgrade --apply` preserves only `.claude/CLAUDE.md`, `modes/_stack.md`, `settings.local.json`, `commit-layers.txt`; `project-rules`, `team-protocol`, `cto.md` in `.claude/plugins/` get overwritten — `diff` before an upgrade. History: `docs/claude/LEAD_RULES.md` → «Standing rules».

Writing or editing a rule (owner, 2026-12-09, after claude.dev «Unhobbling agent harnesses»):
- State the goal, why it matters and when the rule applies. Prescribe steps only where their order or completeness matters.
- No booster words (STRICT, MUST, IMPORTANT, CRITICAL, «no exceptions»): current models read them as an uncalibrated effort signal. Work looks shallow → raise the agent's `effort` before adding a rule.
- No «double-check your work» rituals and no checker on each step inside a task (each tool call, each edit): the stages above check finished results against acceptance criteria. Hard limits stay as backstops and say what they guard.
- A rule the current models no longer need is deleted, not kept «just in case». After a large rules change, run `/doctor prompt-audit` (audits CLAUDE.md and skills).

## Team mode — agents that live in the session (`/dev:team`, since 2026-09-02)

Protocol: `.claude/commands/dev/team.md`. Fable (`cto`) — only phase acceptance / merge gate / arbitration / escalation, never per task.
Only the lead merges; one worktree per writer, at most three writers at once. No role without a task: spawn the minimal roster.
Escalation: the asker messages the higher role by name; outside a team it ends with `ESCALATION -> <role>` (question / tried / blocked on / files) and the lead spawns that role; the lead relays, never answers in place of the higher role.
Engine limits: re-check them after a Claude Code upgrade.
Roles, hooks, git, engine limits: `docs/claude/LEAD_RULES.md` → «Team mode».

## Persistent agents across a track — re-summon, don't respawn

- Address = agentId, never the name; keep an `agentId` table in the handoff.
- Developer: one per track while its context is under the handoff threshold (~150k); review fixes go to the author before its handoff; set the threshold after the review nits close. Past it, the next task goes to a fresh developer briefed with the plan and the previous task's report file: one task already drives an implementer to 287–371k (`team-protocol` §6).
- Re-summon for review fixes and round 2 (≤ 10 calls); a whole next subtask on the same agent only under the threshold.
- Reviewer round 2: re-summon the round-1 reviewer by agentId. Exception (owner, 2026-10-18): any agent of any role and model whose spend has grown large (soft mark ~400–500k tokens; 200–400k is normal for an Opus reviewer) — the lead decides alone, no coordinator signal: a fresh agent briefed with the previous report file and the diff since, or a narrower scope.
- Tester and round-1 reviewer stay fresh relative to the code.
- No standing "expert" agent: write `docs/maps/<subsystem>.md`. Anyone re-summoned after a spec change gets the spec SHA and an order to re-read the section.
- The live stand stays mandatory before merge.

Measurements: `docs/claude/LEAD_RULES.md` → «Persistent agents».

## Language policy

All user-facing output is in Russian: the owner reads Russian. Files only a model reads stay English (last row).

| What | Language | Why |
|------|----------|-----|
| Chat responses to user | **Russian** | User is Russian-speaking |
| Code comments | **Russian** | Readability for the user |
| Documentation (README, STATUS, descriptions) | **Russian** | User reads these |
| Reports, handoffs, session logs | **Russian** | User reads these |
| Plans (workspace/plans/, apps/*/plans/, projects/*/plans/) | **Russian** | User reviews and edits plans |
| Wiki articles | **Russian** | Target audience is Russian |
| Technical terms (pipeline, frontmatter, RAG, etc.) | English as-is | Standard terminology |
| `.claude/` files: CLAUDE.md, agent prompts, skills, commands, memory, settings.json | English | Token efficiency, model-read files (owner 2026-10-05: everything a model reads is English) (root `CLAUDE.md` is Russian: the owner reads it) |

- the native `language` key in `.claude/settings.json` reinforces this (`project-rules` §6)
- Internal reasoning can be in any language — only output matters
- Explanations to the owner and between roles follow STE-80: `.claude/skills/project-rules/ste-80.md`.

## Commands — quick reference

Names are the real paths under `.claude/commands/` (77 on 2026-10-26; recount: `find .claude/commands -name '*.md' | wc -l`):

- **Dev:** `/dev:plan`, `/dev:implement`, `/dev:test`, `/dev:review`, `/dev:debug`, `/dev:ship`, `/dev:pipeline`, `/dev:team`, `/dev:adr`, `/dev:plan-status`
  (bare `/plan` and `/review` are Claude Code built-ins — plan mode and PR review)
- **Spec:** `/dev:spec:spec`, `/dev:spec:spec-sync`
- **Quality:** `/mcp-sentrux:sentrux-{health,dsm,gaps,check}`, `/mcp-qex:qex-status`, `/core:quality:{code-stats,test-ratio,arch-review,doctor,lint-agents}`, `/core:quality:lint-settings` (owner)
- **Analysis:** `/analysis:{channel-map,message-contracts,graph-slice}`, `/core:analysis:todo-inventory`
- **Memory:** `/core:memory:init` (owner), `/core:memory:{search,status,remember}`
- **Infra:** `/infra:validate`, `/core:infra:{fw-test,cold-start,run-proto,diagrams}`, `/core:infra:clean-cache` (owner)
- **Team:** `/core:team:{team,hire,handoff,docs,wrap-up}`

## MCP routing (orchestrator + subagents)

Servers per role: `docs/claude/LEAD_RULES.md` → «MCP routing». Before first use `Read` `.claude/plugins/<id>/README.md`; a server absent from `.mcp.json` → `Grep`/`Read`; one server answered → don't re-check another.
Debug and test the backend through `backend_ctl` (`BACKEND_CTL=1`; the same router messages as the GUI); `qt-mcp` only to test the GUI itself; no ad-hoc psutil.
Servers with docs: `docs/claude/LEAD_RULES.md` → «MCP routing».
Refactoring (rename, move, split, API or IPC change) → every code tool: `project-rules` §3 «Refactoring: use every code tool».

## Scope and ambiguity

- Deliver what was asked, at the scope intended. State the assumptions the work rests on; when readings would lead to materially different work, list them and ask instead of picking one silently; make routine judgment calls yourself.
- Smart-zone: quality degrades past ~100k tokens; watch the budget early. Boundary protocol: `.claude/skills/project-rules/session-boundaries.md`.

## Token discipline (baseline & tool output)

Never trade reasoning quality for tokens. Lean output at the source (`pytest -q --tb=short`, `ruff check -q`); debugger/tester get full output; read the 3 files that matter, not 20 (qex / targeted `Grep`); MCP tool search is on by default — set `ENABLE_TOOL_SEARCH=false` only if a gateway rejects it; CLI over MCP for one-off ops; disable unused servers in `enabled.yaml`, audit with `/context`. Unavoidable `/compact` → focus files + tests + plan path; at a boundary prefer `/clear` + handoff. Details: `docs/claude/LEAD_RULES.md` → «Token discipline».

- Long logs → `log-reader`, test or build runs → `test-runner`, broad search → `Explore` (all `haiku`, read-only, `.claude/agents/core/`). Check a subagent's claim at the cited `path:line` before an edit rests on it.
- Subagent effort follows task difficulty (owner, 2026-11-10): the lead passes `effort` on every Agent call. `low` for a lookup with one obvious answer; `medium` for a mechanical or bounded job (grep, inventory, test run, simple docs); `high` for ordinary code, tests and docs with a clear spec; `xhigh` for design, concurrency, IPC and review verdicts; `max` only when the owner asks. Never below the role's `effort:` in its file for `reviewer` and `cto` (raise only). When unsure, one level lower, and raise on a failed result, not the other way round.
- When a task does not come out: verify with tests first, then raise effort one level, and only then take a stronger model. `/compact` before switching model.

## Project layout — where to write and where to read

| What | Path |
|-----|------|
| Code | root `CLAUDE.md` → «Ключевые пути» |
| Commit guide | `.claude/COMMIT_GUIDE.md` |
| Plans / session logs | `plans/`, `docs/sessions/YYYY-MM-DD.md` (`/core:team:wrap-up`) |
| Open questions | `docs/claude/OPEN_QUESTIONS.md` |
| Commands/Agents/Skills | edit `.claude/plugins/<id>/…`, then copy to `.claude/{commands,agents,skills}/` |

Thread: `/dev:plan` → `/dev:implement Task X.Y` → commit with `Refs:` → `/dev:ship` → `/core:team:wrap-up`. Full table: `docs/claude/LEAD_RULES.md` → «Project layout».

## Memory (OVERRIDE)

Canon: `docs/claude/memory/` (git, both machines); the local auto-memory folder is a cache refreshed from it by `diff`. Cross-role rules stay in `docs/claude/memory/`.
Format and subagent memory: `docs/claude/LEAD_RULES.md` → «Memory».

**Capture rail — when to write.** WHEN: the fix took more than one attempt; a recurring trap;
the user gave a rule/correction; a non-trivial decision outside code/git/plan. FORBID: what
code/git/plan/`CLAUDE.md` already store; one-off details; "might come in handy". Before writing —
`grep` on individual keywords (not the whole phrase); a near-match → UPDATE, not a duplicate.
Manual trigger — `/core:memory:remember` at a verified transition (red→green, decision made).
