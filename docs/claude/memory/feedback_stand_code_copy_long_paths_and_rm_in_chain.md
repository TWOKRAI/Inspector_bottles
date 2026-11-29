---
name: feedback-stand-code-copy-long-paths-and-rm-in-chain
description: "Копия репозитория для стенда в scratchpad: git archive целиком падает на длинных путях Windows (MAX_PATH, long path); rm -rf в одной цепочке — отказ разрешения отменяет всю команду"
trap: "копия репо в scratchpad: архивируй только нужные папки (MAX_PATH); rm -rf в цепочке — отказ всей команды"
trigger:
  commands: ['\bgit\b[^|;&\n]{0,300}[ \t]archive(?![\w-])', '\brm[ \t]+-[a-zA-Z]*(?:rf|fr)[a-zA-Z]*[ \t]']
module: [scripts]
mechanism: [windows-env, live-stand]
metadata:
  type: feedback
  last-verified: 2026-11-29
---

Стенд R2-S1 (2026-11-29) готовили из копии коммита, чтобы не писать `data/` и логи в рабочее дерево. Распаковка
`git archive <sha>` всего репозитория в scratchpad (`...\Temp\claude\<hash>\<uuid>\scratchpad\stand_r2s1\t`) упала:
`FileNotFoundError` на файле `scripts\commit_audit\tests\fixtures\real\...\29239a1a-....jsonl` — путь длиннее предела
Windows. Следующая команда делала три вещи сразу (правка скрипта, `rm -rf` недораспакованного каталога, повторный
запуск); в разрешении отказали, и не выполнилось ничего. Стенд встал, окно нагрузки сгорело впустую.

**Why:** корень scratchpad уже длинный, а в репозитории есть фикстуры с длинными именами; отказ в разрешении относится
ко всей команде, и по нему не видно, какая часть не понравилась.

**How to apply:** для копии под стенд брать только нужные папки (без `docs`, `plans`, `scripts` с фикстурами,
`.claude`) и короткое имя каталога. Не удалять неудачную копию: распаковать в новый каталог. Удаление, если без него
нельзя, — отдельным вызовом через `python -c "import shutil; shutil.rmtree(...)"`, и только своего каталога.
Сценарий подготовки проверить одним запуском до того, как брать окно нагрузки. В копии из `git archive`
`multiprocess_prototype/run.py` не находит `.venv`; обход того же дня — свой запускатель, зовущий
`launch(project_root=<главная копия>)` при коде из копии.

Related: [[feedback-a-silent-fallback-hides-a-tool-that-always-fails]]
