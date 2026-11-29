---
name: feedback_scratchpad_lies_inside_a_home_git_repo
description: "scratchpad агента лежит внутри git-репозитория домашней папки: сбой cd в пробном скрипте уводит git config/commit/push туда / the scratchpad sits inside the home git repo, a failed cd in a throwaway-repo script runs git against it"
module: [scripts]
mechanism: [git, windows-env]
role: [manager]
metadata:
  type: feedback
  last-verified: 2026-11-28
---

Пробный скрипт в scratchpad делал вложенные репозитории через `git clone`, потом `cd A`. Клон упал: глобальный
файл исключений не дал `git add` для `.claude/settings.local.json`. `cd` молча не сработал, и `git config user.*`,
`add`, `commit`, `push`, `pull` ушли в репозиторий домашней папки пользователя. Коммит остановил только чужой
старый `index.lock`; запись в config и fetch прошли.

**Why:** вне репозитория git поднимается вверх до ближайшего, а scratchpad лежит под домашним репозиторием.

**How to apply:** в скриптах с одноразовыми репозиториями — `set -eu`; каждый вызов как `git -C <dir>` после
проверки, что `git -C <dir> rev-parse --show-toplevel` равен `<dir>`; подпись коммита через переменные окружения;
никогда `git config` без `-C`; для исключённых путей `add -f`.
