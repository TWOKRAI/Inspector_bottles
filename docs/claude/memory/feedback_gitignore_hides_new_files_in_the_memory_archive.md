---
name: feedback_gitignore_hides_new_files_in_the_memory_archive
description: "новый урок в docs/claude/memory/_archive/ молча не попадает в коммит: правило _archive/ в .gitignore накрывает и архив памяти / a new file in the memory archive is silently ignored by git"
module: [scripts]
mechanism: [git, docs]
metadata:
  type: feedback
  last-verified: 2026-11-28
---

В корневом `.gitignore` есть строка `_archive/` (строка 148), она накрывает `docs/claude/memory/_archive/`. Уже
отслеживаемые файлы там работают как обычно. Новый файл `git status` не показывает, `git add <путь>` отказывает, а
`git add docs/claude/memory` молча проходит мимо. `git mv` отслеживаемого файла в архив проходит.

**Why:** перенос уроков в архив через «записать новый файл» теряет урок без единой ошибки.

**How to apply:** переносить только `git mv`; новый файл в архиве добавлять `git add -f`; после коммита проверять
`git ls-files docs/claude/memory/_archive` и счёт файлов. Касается задачи 3.3 плана `memory-tidy`.
