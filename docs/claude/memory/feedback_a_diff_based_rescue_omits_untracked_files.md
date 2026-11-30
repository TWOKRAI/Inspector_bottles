---
name: a-diff-based-rescue-omits-untracked-files
description: "git diff, git grep AND sentrux check silently skip untracked files: a diff-patch rescue loses them, and an acceptance grep for a forbidden import on a new file passes vacuously before git add. Saving an abandoned worktree as a git diff patch silently omits every untracked file — rescue with a branch from its HEAD instead, and never say \"saved\" without counting the overlap with the target branch (патч diff теряет untracked-файлы; спасать веткой)"
mechanism: [git]
metadata:
  type: feedback
---

Правило: брошенное дерево спасать **веткой от его HEAD**, а не патчем. `git diff` не видит
untracked-файлы, поэтому патч отвечает не на вопрос «сохранена ли работа», а на вопрос
«сохранены ли изменения tracked-файлов» — и разница молчит.

**Как поймано (2026-09-06, `D:/wt_cto`).** Я снял два патча перед предполагаемым сносом
worktree и доложил владельцу «патчи сохранены». Патчи верны для **12** tracked-файлов и
не содержат **ни одной строки** untracked-теста на 454 строки — грепнул по обоим, 0 вхождений.
Попасть он туда не мог никогда, сколько ни ищи. Соседняя сессия сделала ветку
`rescue/wt-cto-task-2-11` от `3ef53392` — 14 файлов, 800 вставок, тест внутри.

**Класс дефекта — не опечатка, а несовпадение границы инструмента с границей задачи.**
Спрашивают про работу, отвечают про подмножество, которое умеет видеть инструмент, и ответ
звучит полным. Тот же класс, что битая ссылка `QUEUE.md:194`: файл на диске есть, для всех
остальных его нет.

**Как применять:**
- спасать веткой от HEAD брошенного дерева — untracked едет вместе, и работа ложится в git,
  а не в файл рядом с ним;
- если патч всё же нужен — рядом класть `git status --porcelain` и **сверять число файлов**
  с числом `diff --git` в патче;
- перед словом «спасено» считать **пересечение с целевой веткой**: у нас из 279 добавленных
  строк 231 уже были в closure, уникальны 48, а по одному файлу впереди была наоборот
  closure (класс `TestADegenerateTickIsNotATick` на 76 строк, которого в wt_cto нет).
  Это не «свежая работа под сносом», а разошедшаяся ветка с одним неприземлённым механизмом;
- говорить вслух, что сравнение **множеств строк завышает уникальность**: строка,
  переписанная в целевой ветке другими словами, попадает в «уникальные»;
- архивную ветку, которую не прогоняли тестами, так и называть — архив, а не рабочая ветка.

Смежное: [[feedback_a_peer_session_shares_the_tree]],
[[project_shared_tree_provenance_forensics]], [[feedback_plausible_is_not_verified]],
[[feedback_worktree_stale_base]].

**Та же слепота у `git grep` (T3.3, 2026-10-12).** Проверка приёмки «`git grep -nE <запрещённый импорт> -- <папка>` → exit 1»
для НОВОГО файла до `git add` пустая: `git grep` ищет только по отслеживаемым файлам, rc=1 получается
без чтения файла. Гонять `git grep --untracked -nE …` (опция ДО шаблона; после шаблона она читается
как ревизия: `fatal: unable to resolve revision: --untracked`) или после `git add`, и доказать, что
файл в выборке: `git grep --untracked -c <имя из файла> -- <папка>` → `program.py:3`. Триггер:
строка ACCEPTANCE вида «grep → пусто» в брифе на новый файл.

**Та же слепота у `sentrux check` (F3, 2026-11-30).** Он берёт файлы из `git ls-files`: при двух новых
незакоммиченных файлах прогон показал `git ls-files: 11295 total` и их не читал. Не трогая настоящий индекс:
скопировать `$(git rev-parse --git-path index)` в scratchpad, `GIT_INDEX_FILE=<копия> git add -N <файлы>`,
`GIT_INDEX_FILE=<копия> sentrux check .` → `11297 total`. `atlas check` строит `HEAD` и незакоммиченного тоже не видит.
