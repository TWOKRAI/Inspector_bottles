# Дизайн: плагин памяти агентов `memory`

- **Дата:** 2026-11-28 · **Статус:** DRAFT · **План:** [plan.md](plan.md), задача A шага 2
- **Основание:** `docs/reports/2026-11-28_memory-audit.md` и замеры ниже (main checkout `092f90842`, claude_seed `8038b4c`)
- Факты о Claude Code с пометкой «по докам» взяты из code.claude.com (memory, sub-agents, plugins, hooks) 2026-11-28; я их не воспроизводил.
- **Состояние ветки:** шаг 1 плана сделан. Task 1.1 — `62e314f36`, `BY-MODULE-mechanism.md` 44 193 Б (замерено).
  Task 1.2 — `e587042cd`. Task 1.3 (поиск видит архив) входит в T2 ниже.

## 0. Вердикт: готовое + тонкий свой слой

**Рекомендую: брать готовое у самого Claude Code, своё — только тонкий слой.** Готовый плагин памяти не ставить.

Критерии выбора (все обязательны): уроки — обычные `.md` в git; без внешней службы, БД и LLM; работает у субагентов;
работает на Windows; урок доходит до агента в момент ловушки; движок можно заменить за день.

- Готовые плагины (по веб-поиску, не проверено): claude-mem (SQLite+Chroma, ИИ-наблюдатель), basic-memory
  (AGPL, SQLite+вектора), memsearch (Milvus Lite, модель ≈ 558 МБ), mem0/supermemory (облако). Все требуют БД или
  службу. Ни один не выдаёт урок в момент ловушки. Ближе всех — lessons-learned (Node, 0 звёзд): хук `PreToolUse`
  сверяет путь и команду и подмешивает урок. Берём идею, не код.
- В claude-plugins-official плагина памяти нет (по веб-поиску). Memory tool API — это файлы без поиска.
- Что берём у Claude Code (не пишем сами): загрузка `MEMORY.md` в главную сессию, хуки с `additionalContext`,
  команды, раскладка плагина.
- Своё: формат урока, один CLI на stdlib, один хук «ловушка → строка», журнал попаданий.

**Почему это устоит в 2027.** Claude Code может сам научиться выдавать память по пути или команде. Тогда мы удаляем
хук и CLI, а уроки остаются: это обычные файлы с frontmatter. Наш долгий актив — 600+ уроков с полем `trap:`, а не
движок. Движок — около 500 строк, его не жалко выбросить.

## 1. Что есть сегодня

| Механизм | Что делает | Работает? | Улика |
|---|---|---|---|
| `docs/claude/memory/` (канон) | 432 урока + 185 в `_archive/`; индекс `MEMORY.md` 9 585 Б | частично | `_stack.md:84` `memory_dir = docs/claude/memory`; `memory_lint.py` → `index-over-budget` 9585 > 8192 |
| `.claude/memory/` (второй дом) | 44 урока + `MEMORY.md` 11 349 Б; запись идёт: `fd02b9a64` 2026-11-22 «должны жить в канонической памяти» | вредит | см. ниже |
| `.claude/agent-memory/` | 8 заглушек по 302 Б: «уроков здесь нет, ищи `search.py`» | да, как указатель | ни у одного агента нет `memory:` (`git grep '^memory:'` по агентам — пусто) |
| `scripts/memory/` | `search.py`, `tags.py`, `by_module.py`, `_lessons.py` (540 строк) + тесты | да, но слепы к архиву | `_lessons.py:116` берёт только `*.md` верхней папки; `tags.py:15` `import yaml` — не stdlib |
| `BY-MODULE*.md`, `CRAFT-*.md` | сгенерированный и ручной указатели, 196 145 + 40 157 Б | на пределе | `BY-MODULE-mechanism.md` 79 513 Б при пределе 80 000 |
| `core/hooks/session-memory-banner.sh` | строка о памяти при старте сессии | вредит | запуск: «Memory: 46 entries / not wired → plugin doctor . --fix / read .claude/memory/MEMORY.md» |
| `core/scripts/memory_lint.py` | ссылки, размер, устаревание, дубли | да, но под старую схему | проверка `orphan` требует строку в `MEMORY.md` на каждый урок |
| `core/commands/memory/*` | init, remember, search, status | частично | `remember.md:72-76` велит строку в `MEMORY.md` на каждый урок — причина переполнения |
| Кэш автопамяти `~/.claude/projects/<проект>/memory/` | 276 `.md` + `_archive/`; его `MEMORY.md` 10 331 Б грузится в каждую главную сессию | отстал | 366 имён канона в кэше нет; `diff` двух `MEMORY.md` — 154 строки |
| claude_seed: `native_memory.py`, `agent_memory_gitattributes.py`, `scripts/memory_recall.py` | пишет `autoMemoryDirectory`; `merge=union` для agent-memory; поиск строк индекса по словам | под `.claude/memory` | `native_memory.py:53` жёстко `.claude/memory`; `memory_recall.py` `--memory-dir` по умолчанию `.claude/memory` |
| claude_seed, шаблоны агентов dev | `memory: project` у 9 агентов | у нас снято | Atlas 2.4g: +3 821 токен на запуск (`LEAD_RULES.md:404-408`) |
| `D:\PROJECT_INNOTECH\knowledge-base` | копия тех же файлов `core` | — | своего механизма нет |

**`.claude/memory/` подробно.** Кто пишет: лиды других сессий. Их сбивают баннер (строка 38 «read .claude/memory»),
заготовка `core/memory/MEMORY.md` и `modes/dev.md:201` («keeps long-term context flowing into `.claude/memory/`»).
Канон же называют `CLAUDE.md:88`, `.claude/CLAUDE.md` «Memory», `LEAD_RULES.md:397`, `_stack.md:84`.
Вероятная главная причина — вторая машина. `.claude/settings.local.json` лежит в git с флагом skip-worktree
(`git ls-files -v` → `S`). В `HEAD` строка 115 ставит `autoMemoryDirectory` на `/Users/…/.claude/memory`. Там автопамять
грузит и пишет эту папку. Здесь ключа в рабочей копии нет. Это гипотеза: вторую машину я не видел.
Кто читает: баннер, `memory_lint.py` и `memory_recall.py` по умолчанию. `search.py` и субагенты её не видят.
Сверка с каноном по именам:
- 13 имён есть и там, и там. 3 тела совпадают побайтно (все три — в `_archive/` канона). 10 различаются, и во
  всех 10 копия канона новее по дате коммита и почти всегда длиннее;
- 31 урок есть только здесь, в том числе все записи после 2026-11-12 (8 файлов). Сверка только по имени:
  урок мог попасть в канон под другим именем.

**`.claude/agent-memory/`.** Это место нативной памяти субагента (по докам: `memory: project` грузит первые 200 строк
или 25 КБ её `MEMORY.md`). У нас её отключили намеренно. В `core/memory/agent-memory/` лежат 6 старых заготовок
(1,9 КБ) с мёртвой ссылкой на раздел «Subagent-memory» в `CLAUDE.md`. Upgrade вернёт их и `memory: project` в агенты.

**Что даёт сам Claude Code (по докам):**
- автопамять: первые 200 строк или 25 КБ `MEMORY.md` — только главной сессии, субагенты её не получают.
  `autoMemoryDirectory` задаётся абсолютным путём; у нас не задан, значит грузится кэш, а не канон;
- `.claude/rules/*.md` с `paths:` грузятся, когда агент читает или правит подходящий файл (у субагента — не проверено);
- хуки `SessionStart`, `SubagentStart`, `PreToolUse`, `PostToolUse` отдают `additionalContext`, до 10 000 символов.
  У нас уже работает `core/hooks/agent-context-ceiling.sh`: `PreToolUse`, в субагенте (`agent_id` в payload),
  `additionalContext` (`_lib/agent_context_ceiling.py:179`). Урок `feedback_a_hook_dead_on_windows_by_a_trailing_cr.md`:
  до агента доходит только JSON `additionalContext`, текст в stdout не доходит.

**Плагины в этом проекте.** Это не нативная установка. claude-kit кладёт `.claude/plugins/<id>/`, переписывает хуки из
`plugin.json` в `.claude/settings.json` (`settings.json:236` — путь баннера) и копирует команды в `.claude/commands/<id>/`.
Плагин включается строкой в `.claude/enabled.yaml`. Плагин без строки считается выключенным (`reconcile.py:47`).

**Измерение пользы сегодня.** Его нет. Есть только частота поиска: за 14 дней 232 из 440 транскриптов субагентов
вызывали `search.py` со словами (мой grep по шаблону `memory/search.py\" <слово>`, грубая оценка). Попал ли урок
в работу, не знает никто.

## 2. Оставить, убрать, добавить

**Оставить.** Урок = файл с frontmatter (`name`, `description` RU+EN, `module`, `mechanism`, `role`, `metadata`).
Словарь `TAGS.yaml`. Ранжирование `search.py` и проверки `tags.py` — перенести в CLI. Субагент урок не пишет, отдаёт
блок `MEMORY LESSON`, его кладёт лид. Ворота записи (capture rail). Автопамять для главной сессии. Заглушки agent-memory из трёх строк.

**Убрать** (заморозить или перенести, уроки не удаляются):
- второй дом `.claude/memory/` — уроки в канон, `MEMORY.md` — указатель без строк `- [`;
- `by_module.py` и `BY-MODULE*.md`, их заменяют страницы тем (решение A); `CRAFT-*.md` уходят в поле `trap:`;
- шаг 4 `remember.md` (строка в `MEMORY.md` на каждый урок) и проверку `orphan`;
- подсказку баннера «doctor --fix»: она подключит автопамять к неверной папке (`native_memory.py:53`);
- `memory: project` у агентов и 6 старых заготовок agent-memory.

**Добавить.** Поле `trap:` (одна строка ловушки). Поле `trigger:` (пути и команды). Хук «ловушка → строка». Журнал
попаданий. Один CLI. Настройки вместо имён этого проекта в коде.

**Не строить:** векторный поиск и БД (600 файлов grep проходит за доли секунды; qex `docs/` не индексирует);
файл «слово → уроки» (это и есть `search`); ИИ-наблюдатель сессий; память по ролям; выдачу страниц тем через
`SubagentStart` (это килобайты каждому агенту на каждый запуск).

## 3. Плагин

```
.claude/plugins/memory/
  .claude-plugin/plugin.json  хуки: PreToolUse (Edit|Write|Bash) и SessionStart → bin/memory.py hook
  README.md  STATUS.md        контракт: команды, формат урока, настройки, коды выхода
  bin/memory.py               единственная точка входа, только stdlib
  commands/remember.md search.md status.md
  templates/MEMORY.md  agent-memory.md  TAGS.yaml
  tests/
```

Хук зовёт Python напрямую, без shell-обёртки: так ловушка CR из `read < <(...)` не возникает.

**Команды CLI** (`python .claude/plugins/memory/bin/memory.py <cmd>`):
- `search WORDS [--module M] [--mechanism X] [--role R] [--path STEM] [--limit N]` — актив и архив, по `description`,
  `trap:` и имени; `--path` находит файл по старой ссылке;
- `check` — теги, `trap:`, ссылки, размер `MEMORY.md`, архив, `memory:` у агентов, уроки в чужой папке; выход 0/1;
- `build [--check]` — `CONTENTS.md` и `contents/<механизм>.md`; страница больше предела делится по слою, потом на части;
- `hook` — читает JSON хука из stdin, печатает `additionalContext` или ничего;
- `stats [--days N]` — сводка журнала попаданий и поиска.

**Формат урока** — нынешний плюс два поля:
```yaml
trap: "Коммит забирает весь индекс: чужой staged-файл уедет в твой коммит"   # ≤ 120 символов, русский
trigger:                                                                     # необязательно
  commands: ['git add (-A|\.)', 'git commit -a']
  paths: ['scripts/validate.py']
```
Без `trigger:` урок ищется, но хук его не выдаёт.

**Настройки** — ini-блок `.claude/modes/_stack.md` (upgrade его сохраняет): `memory_dir`, `memory_archive = _archive`,
`memory_index_max_bytes = 8192`, `memory_page_max_bytes = 80000`, `memory_tags`, `memory_modules` (файл со списком
модулей), `memory_layers` (таблица «префикс пути → слой»), `memory_hook_max = 3`, `memory_log_dir = .claude/logs/memory`.
В коде нет имён этого проекта. `TAGS.yaml` читается своим разбором узкого подмножества YAML.

**Как урок доходит до агента.** Агент зовёт `Edit`, `Write` или `Bash`. Хук сверяет путь или команду с `trigger:`
всех уроков. Совпало — агент получает до 3 строк `trap: … → <путь>`. Один урок одному агенту выдаётся один раз
(отметки в `memory_log_dir/seen-<agent_id>`). Каждая выдача — строка в `hits.jsonl`: время, сессия, `agent_id`,
тип агента, инструмент, урок. `SessionStart` печатает одну строку: число уроков и где канон.

**Установка в новый проект:** скопировать папку плагина; строка `memory: {}` в `.claude/enabled.yaml`; пересборка
claude-kit (`recompose`; точное имя команды CLI не проверял); ключи в `_stack.md`; `memory.py check --init` создаёт
каталог, `MEMORY.md` и `TAGS.yaml` из `templates/`.

**Почему upgrade не перетрёт.** Папку плагина, которой нет в шаблоне, overlay помечает `USER_PLUGIN`: не
перезаписывает и не удаляет (`compose/overlay.py:68-74`). Overlay ходит только по `plugins/` (`overlay.py:37`),
поэтому `enabled.yaml` и `_stack.md` он не трогает. Уроки лежат в `docs/`, вне `.claude/`. Что upgrade вернёт сам:
`core/commands/memory/*`, баннер, `memory: project` в агентах. Это ловит `memory.py check` после каждого upgrade.
Сам upgrade я не запускал.

**Перенос в claude_seed** (позже, отдельный план): папка плагина → `src/claude_kit_claude/template/plugins/memory/`.
Из `core` уходят `commands/memory/`, `memory_lint.py`, баннер, `memory/`. `native_memory.py` берёт путь из настроек.
`memory_recall.py` заменяет `search --path`. Из шаблонов агентов уходит `memory: project`. После этого upgrade здесь
видит те же байты, и разницы нет. Учесть старое решение seed: `addendum-active-memory.md` (2026-06-19) — «НЕ отдельный
плагин, всё в `core`». Слово владельца «вот должен быть плагин» его отменяет; это надо записать там же.

## 4. Цифры

| Величина | Сейчас | После |
|---|---|---|
| Память в главной сессии на старте | `MEMORY.md` кэша 10 331 Б + баннер ≈ 90 Б | `MEMORY.md` канона ≤ 6,5 КБ (оценка разбора) + строка ≈ 80 Б |
| Память в субагенте на старте | 0 Б: уроки только если сам вызовет поиск | 0 Б |
| Субагенту в момент ловушки | 0 | ≤ 3 строки × ≈ 300 Б ≈ 1 КБ на совпавший вызов, урок однажды |
| Байт прочитать, чтобы найти урок | `search.py` ≈ 1–2 КБ (архив и 31 урок не видны) или `BY-MODULE` до 79 513 | `search` ≈ 1–2 КБ (видно всё) или `CONTENTS.md` ≈ 3 КБ + страница ≈ 6 КБ |
| Ручных указателей | `CRAFT` 40 157 Б | 0 |
| Задержка хука | нет хука | цель ≤ 150 мс на вызов; не замерено |

**Как проверить пользу:**
1. Охват: `stats` по `hits.jsonl` — сколько выдач, каким агентам, какие уроки ни разу не сработали за 30 дней.
2. Повтор ловушки: при обновлении урока «попал снова» дата идёт в `metadata.recurred:`. Сравнить частоту повторов
   у уроков с `trigger:` и без него, за 30 дней до хука и после.
3. Разовая проба: 3 известные ловушки, агент Sonnet, задача-копия, хук включён и выключен. Считаем, обошёл ли агент
   ловушку. Это дорого (≈ 150 тыс.), только по слову владельца.
4. Поиск: `search` пишет запрос и число найденного. Доля пустых ответов — сигнал плохих `description`.

## 5. Задачи

| # | Задача | Level, исполнитель | Файлы | Приёмка | Токены |
|---|---|---|---|---|---|
| T1 | **Первый срез.** `.claude/memory/` → канон: 31 урок с метками в `docs/claude/memory/`, перед этим `search` на дубли под другим именем; 10 разных пар — прочитать обе, старая → `_archive/<имя>_v0.md`; 3 одинаковых — по Q3; `.claude/memory/MEMORY.md` → указатель из 3 строк без `- [` | Middle, developer | `.claude/memory/*`, `docs/claude/memory/*` | `search.py` находит каждый из 31; `tags.py --check` зелёный; в `.claude/memory/` нет уроков; баннер больше не шлёт туда | ≈ 120 тыс. |
| T2 | **[VERTICAL SLICE]** плагин: `plugin.json`, `bin/memory.py` с `search` (актив + архив) и `hook`, `hits.jsonl`, `trap:` и `trigger:` у 10 уроков из `MEMORY.md` §1, строка в `enabled.yaml`. Module contract: new-full | Senior+, teamlead; tester до кода | `.claude/plugins/memory/**`, `.claude/enabled.yaml`, 10 уроков | живой субагент на `git add -A` цитирует строку ловушки; в `hits.jsonl` строка с его `agent_id`; второй вызов — без выдачи; хук на Windows с CRLF-путём; медиана ≤ 150 мс на 20 вызовах | ≈ 350 тыс. |
| T3 | `check`: перенос `tags.py` и нужного из `memory_lint.py`, без `yaml`; новые коды `no-trap` (предупреждение), архив, `memory:` у агентов, уроки вне канона; `validate.py` проверка 8 зовёт его | Middle+, developer | `bin/memory.py`, `tests/`, `scripts/validate.py` | те же ошибки, что `tags.py`, на тех же входах; `memory:` в агенте даёт код | ≈ 250 тыс. |
| T4 | `build`: страницы тем вместо `by_module.py`, деление по слою и на части; `validate.py` проверка 9 | Middle+, developer | `bin/memory.py`, `tests/`, `scripts/validate.py` | ни одной страницы больше предела при 2× уроков; каждый урок ровно на одной странице | ≈ 300 тыс. |
| T5 | данные (задача B разбора): `trap:` ≈ 600, метки архива, 22 слияния, `git mv` в `_archive/`, новый `MEMORY.md` | Middle, sonnet пачками по 30 | `docs/claude/memory/**` | `check` и `build --check` зелёные; `MEMORY.md` ≤ 8 КБ | ≈ 700 тыс. |
| T6 | команды плагина вместо `core/commands/memory/*`; `project-rules` §8 и зеркало; `scripts/memory/*` — обёртки в 3 строки; `core` — указатели | Middle, developer | ≤ 6 файлов | старые вызовы `scripts/memory/search.py` работают; `remember` не пишет строку в `MEMORY.md` | ≈ 150 тыс. |
| T7 | автопамять на канон (по Q1): `.claude/settings.local.json` убрать из git (он по-машинный, путь у каждой машины свой); на каждой машине `autoMemoryDirectory` = абсолютный путь канона в main checkout; 14 файлов только из кэша — разобрать | Middle, лид с владельцем (настройки правит только владелец) | `.claude/settings.local.json`, `.gitignore`, `_local/` | на обеих машинах главная сессия грузит `MEMORY.md` канона (проверка: строка-метка в нём видна в `/memory`) | ≈ 60 тыс. |

T1 полезен сам: новые уроки перестают теряться сегодня. T2 полезен сам: он отвечает на главный вопрос — доходит ли урок.
После T2 можно остановиться и смотреть `hits.jsonl` две недели. **Итого ≈ 1,9 млн токенов** (T3–T5 — это задачи A и B
разбора; там была оценка 1–1,5 млн). Перенос в claude_seed сюда не входит.

## 6. Вопросы владельцу

1. **Автопамять смотрит прямо на канон?** Тогда кэш не нужен, и `diff` руками тоже. Машинные уроки — в `_local/`
   внутри канона, папка в `.gitignore`. Минус: главная сессия может сама записать файл в канон без меток — его поймает
   `check`. *Рекомендую: да.*
2. **Кому хук выдаёт ловушки?** Варианты: только субагентам или всем, включая лида. *Рекомендую: всем, не больше
   3 строк на вызов, урок однажды на агента.* Лид тоже наступает на `git add -A`.
3. **Можно ли удалить 3 побайтно одинаковые копии из `.claude/memory/`?** Это тот же случай, что две копии архива,
   на которые вы уже дали слово. *Рекомендую: да; история git их хранит.*

## Что не проверено

- Доходит ли `additionalContext` из `PreToolUse` и `SubagentStart` до модели субагента: есть только косвенная улика
  (хук бюджета контекста). Проверка — приёмка T2.
- Грузятся ли `.claude/rules` с `paths:` у субагента. Если да, часть хука можно заменить ими (на один слой меньше).
- Что делает `claude-kit upgrade --apply` с плагином `memory`: я читал только docstring `overlay.py`, не запускал.
- `CLAUDE_PLUGIN_DATA` при раскладке claude-kit, скорее всего, не задан; поэтому журнал — в `.claude/logs/`.
- 31 урок сверен с каноном только по имени. Счёт вызовов `search.py` — grep по шаблону, грубо.
- Кто писал в `.claude/memory/` с 2026-11-12: версия «вторая машина и её `autoMemoryDirectory`» не проверена.
- Мелкие расхождения вызова поиска (`Explore.md:37`, `remember.md:43` — голый путь, `project-rules` — через
  `git-common-dir`) чинит T6; поштучно я их не сверял.
- Готовые плагины — по веб-поиску одного агента, ничего не ставилось.
