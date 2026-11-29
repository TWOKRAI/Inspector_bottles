---
name: feedback-commit-takes-the-whole-index
description: "git commit забирает ВЕСЬ индекс (index) — ранний git rm уезжает в чужой коммит; сорванный pre-commit прячет несохранённые правки в свой патч и при откате auto-fix молча теряет незастейдженные правки; ruff-format в hook → re-stage и новый commit (не amend); commit-msg trailer: хук терпит перенос"
trap: "git commit берёт весь индекс: ставь только свои пути (git add <файлы>), без add -A / add . и commit -a"
trigger:
  commands: ['\bgit(?:\.exe)?"?(?:[ \t]+(?:(?:-[Cc]|--(?:git-dir|work-tree|namespace|config-env))[ \t]+(?:"[^"\n]*"|\x27[^\x27\n]*\x27|[^\s"\x27])+|(?!(?:-[Cc]|--(?:git-dir|work-tree|namespace|config-env))[ \t])-{1,2}[A-Za-z][\w-]*(?:=\S+)?)){0,20}[ \t]+add(?:[ \t]+(?:-[a-zA-Z]+|--[\w-]+)){0,20}[ \t]+(?:-[a-zA-Z]*A|--all\b|(?:--[ \t]+)?\./?(?=[\s;&|)"\x27]|$))', '\bgit(?:\.exe)?"?(?:[ \t]+(?:(?:-[Cc]|--(?:git-dir|work-tree|namespace|config-env))[ \t]+(?:"[^"\n]*"|\x27[^\x27\n]*\x27|[^\s"\x27])+|(?!(?:-[Cc]|--(?:git-dir|work-tree|namespace|config-env))[ \t])-{1,2}[A-Za-z][\w-]*(?:=\S+)?)){0,20}[ \t]+commit(?![\w-])[^|;&\n]{0,300}[ \t](-[a-zA-Z]*a|--all\b)']
mechanism: [git, hooks]
merged_from: [feedback_commit_msg_format, feedback_precommit_rollback_drops_unstaged_edits]
metadata:
  type: feedback
---

Две ловушки коммита, каждая стоила времени в один заход (2026-08-10, фаза D):

1. **`git commit` коммитит индекс целиком, а не перечисленные пути.** Удаления,
   сделанные `git rm` в начале сессии, лежали в индексе и уехали в первый же
   коммит другой задачи: 34 удалённых файла D2 оказались внутри `fix(store): D3`.
   Лечится либо `git commit -- <пути>`, либо `git reset` перед каждой группой и
   `git add -A <пути>` ровно своей задачи. Проверять — `git show --stat` СРАЗУ
   после коммита, а не в конце.
2. **Сорванный хук pre-commit не возвращает спрятанное.** При наличии
   незастейдженных правок pre-commit прячет их в `~/.cache/pre-commit/patchNNN`.
   Если хук (`ruff format`) что-то переформатировал, восстановление патча падает
   с «patch does not apply», и **рабочее дерево остаётся без правок** — выглядит
   как потеря работы. Правки живут в том самом файле-патче: возвращать
   `git apply --3way <патч>`. Профилактика: прогнать `ruff format` по своим
   файлам ДО `git add`, тогда хуку нечего менять.

**Why:** обе ловушки тихие — первая портит трассируемость (`Refs:` указывает не
на ту задачу), вторая выглядит как исчезнувший час работы.

**How to apply:** перед серией коммитов — `git status --short`; стейджить
группу, коммитить, немедленно `git show --stat`. Форматирование — до `git add`.
Родня: [[feedback_commit_msg_format]], [[feedback_precommit_stash_collision_2plus_agents]].

## Слито из feedback_commit_msg_format (_archive/feedback_commit_msg_format.md)

**pre-commit ruff-format модифицирует свежие файлы → коммит падает.**
Хук `ruff format` переформатирует только что отредактированные файлы (часто схлопывает многострочные вызовы/lambda в одну строку) → pre-commit «files were modified by this hook» → коммит НЕ создан.
**How to apply:** после такого падения — повторно `git add` изменённых файлов + НОВЫЙ commit (НЕ amend, т.к. коммита ещё не было). Это же касается hook'а end-of-files/trailing-whitespace для md-файлов (память/планы) и авто-дописывания `docs/sessions/<date>.md` (его тоже добавлять в commit).

Пункт 1 исходной записи («trailer одной строкой») УСТАРЕЛ и не перенесён: с 2026-07-14 хук `validate_commit` терпит перенос `Why:`/`Layer:` (git-стиль фолдинг, регресс-тест `scripts/validate_commit/tests/test_validate_commit.py`); одна строка на trailer — лишь предпочтение для чистого diff.

## Слито из feedback_precommit_rollback_drops_unstaged_edits (_archive/feedback_precommit_rollback_drops_unstaged_edits.md)

Если хук pre-commit что-то авто-исправил (`ruff format`) **и** в дереве есть незастейдженные
правки, pre-commit пытается наложить свой патч поверх возвращаемого стеша, получает конфликт и
делает «Rolling back fixes». Откат **не сообщает о потере**: коммит не создаётся, а
незастейдженная правка в постороннем файле исчезает.

**Живьём (2026-08-14, Task 3.1).** Коммит кода упал так:

```
ruff format .......... Failed  - files were modified by this hook
[WARNING] Stashed changes conflicted with hook auto-fixes... Rolling back fixes...
error: patch failed: docs/claude/memory/MEMORY.md:61
error: docs/claude/memory/MEMORY.md: patch does not apply
```

После этого `MEMORY.md` пропал из `git status` вовсе — строка индекса, дописанная агентом,
откатилась к HEAD. Файл записи при этом остался untracked, то есть потеря была ЧАСТИЧНОЙ и
незаметной: запись есть, ссылки на неё нет.

Отдельный участник конфликта — хук `append session log to docs/sessions/`: он дописывает файл на
каждом коммите, и этот же файл почти всегда висит в состоянии `MM` (застейджен и снова изменён).

**Как применять.** Перед `git commit`:

1. `git status --porcelain` — не должно остаться строк с изменением во ВТОРОЙ колонке
   (` M`, `MM`); `git add` их или отложи явно;
2. если хук всё же переформатировал — `git add` затронутые файлы и повторить коммит
   ([[feedback-commit-msg-format]]);
3. после падения коммита **проверить соседние файлы**, а не только те, что коммитил: откат мог
   съесть чужую правку. Дешёвая проверка — `grep` по ожидаемой строке, а не взгляд на `git status`
   (в статусе потеря выглядит как чистота).

Связано: [[feedback-commit-msg-format]], [[feedback-commit-takes-the-whole-index]],
[[feedback-plan-dual-save]].

#### Второй случай, 2026-09-03 — и он показывает, как это выглядит изнутри

Правка теста (`test_road_cost_hazards.py`, привязка подставных часов к своему потоку) была
применена и **проверена прогоном** — «2 passed», затем красный 2/2 на заплате. Через несколько
шагов файл вернулся к прежнему виду: `grep -c threading.get_ident` дал **0**, и в `git status`
файла не было вовсе. Между правкой и потерей своего коммита я не делал — стеш-цикл `pre-commit`
крутила **чужая сессия**, которая в это время перелопачивала `.claude/` (новые агенты, скиллы,
`.gitattributes`).

**Чем это опасно именно так:** зелёный прогон уже был, и память говорит «сделано». Ни одного
сигнала о потере нет — статус чист, тесты (старые) зелены. Заметил только потому, что перед
коммитом сверил `git diff --cached --stat` со списком файлов, которые собирался внести, и одного
не хватило.

**Правило, которое из этого следует:** в общем дереве коммитить правку СРАЗУ после того, как она
проверена, а не копить несколько правок до конца задачи. И перед коммитом сверять состав
`--cached` со своим списком поимённо, а не глазами по диффу. Родня:
[[feedback_precommit_stash_collision_2plus_agents]], [[feedback_a_peer_session_shares_the_tree]].
