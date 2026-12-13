# Аудит планов, группа C — tier «queue», кроме группы D (2026-12-09)

Читающий аудит: тесты, стенд и код не запускались, планы не правились. Статус задач — по `git merge-base --is-ancestor` и по наличию кода
в `main` (на 2026-12-09), шапкам не верил. Скрипт `plans_progress.py --json` показал 35 планов tier «queue»; без группы D осталось
19 записей = 18 планов (`lifecycle-stop-ownership` скрипт считает дважды: файл `.md` и каталог `tasks/`).

## 1. Коротко

- В 1.0 из этих планов нужны всего **3 задачи**: `observability-signal-contracts` 0.14a, 0.14b, 0.15 (строки ORDER 2.9 и 5.2), плюс приёмка
  фазы ProcessManager у `cto` по `lifecycle-stop-ownership` (строка 4.6; отдельной задачи с номером у неё нет). Остальное — 2.0 или без места в очереди.
- Открыто всего ≈ 155 задач (pending, in_progress, blocked): из них 66 в `observability-signal-contracts`, 33 в `framework-architecture-rework`, 21 в `gui-constructor`.
  Из ≈ 155 для 1.0 нужны 3.
- Закрыты полностью, можно в архив: `observability-closure` (33 из 33, 37 сняты), `backend-ctl-review-remediation` (4 из 4, 14 сняты,
  преемник — signal-contracts), `code-reader-sdk` (3 из 3), `lifecycle-owner-scope` (закрыт владельцем 10-13, 19 задач FREEZE).
- Все «done» с хэшем (≈ 105 задач в этих планах) — коммиты в `main`, расхождений 0. Проверил только наличие коммита в `main`, не работоспособность.
- Нашёл брак в `ORDER.md`: строка 44 (`observability-signal-contracts`, 2.12) оборвана на `| 2.12` — нет ячейки «Заметка» и закрывающей `|`.

## 2. Таблица по планам

Мера «живых» — открытых задач (pending / in_progress / blocked), без deferred и superseded.

| План | В ORDER | 1.0 / 2.0 | Итог | Живых |
|---|---|---|---|---|
| observability-signal-contracts | 2.9 (0.14a), 5.2 (0.14b, 0.15), 44 (2.12; строка битая) | 1.0: 3 задачи; остальное 2.0 | оставить; срез 0 влит, срезы 1–4 заморозить в 2.0 | 66 (+1 deferred); из них 1.0: 3 |
| lifecycle-stop-ownership | 4.6 (приёмка), 31 (1.9c), 51 (C-137) | 1.0: только приёмка `cto`; задачи 2.0 | оставить; починить двойной учёт (`.md` и `tasks/`) | 6 по `.md` (1.7, 1.9a*, 1.9c, 3.1–3.3); живых по факту 5 |
| lifecycle-owner-scope | нет | — (закрыт 10-13) | в архив: 8 done, 19 FREEZE по решению владельца | 0 |
| gui-constructor | 33 | 2.0 | оставить как единый план «GUI 2.0» (см. §4) | 21 (+1 deferred) |
| gui-service | 33 (вместе) | 2.0 | влить в gui-constructor | 11 |
| frontend-constructor | 33 (вместе) | 2.0 | влить в gui-constructor; блок В (13 blocked) заморожен | 5 pending + 13 blocked |
| transport-single-policy | нет | 2.0 | заморозить; с 2026-10-04 план не трогали | 5 (+7 deferred) |
| pipeline-node-timing | нет (ушёл при решении О-16) | 2.0 | заморозить; T1 влит, T2–T4 не начаты | 3 |
| observability-closure | нет | — | в архив | 0 |
| backend-ctl-review-remediation | нет | — | в архив (преемник — signal-contracts) | 0 |
| otel-export | нет | 2.0 | заморозить; 3.10 из signal-contracts — дубль (§4) | 8 (6 pending, 1 in_progress, 1 blocked) |
| framework-architecture-rework | 42 | 2.0 | заморозить как DRAFT ред. 3 (08-17); не принят | 34 |
| code-reader-sdk | нет | — | в архив (дочерний, 3 из 3) | 0 |
| qr-code-reader | 35 | 2.0 (ПЛК; решение 24) | заморозить; камерная часть уже в device-common-base | 6 (2 in_progress — железо) |
| plans-progress-dashboard | нет | 2.0 (инструмент владельца) | оставить в «М»; ничего срочного | 9 |
| commit-mechanism | нет | — | закрыть: хук работает, 3.1/3.2 — в backlog | 2 |
| atlas | 27b (6.0–6.2), 38 (2.1…) | 2.0 | оставить; 6.0–6.2 — место в очереди не решено | 9 (8 pending + 2.4 in_progress) |
| memory-rules-delivery | 39 | FREEZE | оставить заморожённым; 0.3 просрочена с 11-10 | 1 |

\* 1.9a в чекбоксе `.md` pending, но `worker_module/keyed_executor.py` и его 4 теста в `main`, а в версии `tasks/` она done. Шапка врёт.

## 3. Нужное для 1.0 из этих планов

| Задача | Строка ORDER | Доказательство, что не сделана |
|---|---|---|
| signal-contracts 0.14a: `state.get` отдаёт возраст и класс свежести | 2.9 | `git grep with_age` по `multiprocess_framework` и `backend_ctl` — 0 попаданий; теста `test_state_get_with_age.py` нет; `ready` в скрипте |
| signal-contracts 0.14b: метка свежести у `devices.*` | 5.2 | зависит от 0.14a; в ORDER «после 0.14a, журнала, серво»; кода нет |
| signal-contracts 0.15: страница событий отличает «пусто» от «наблюдения нет» | 5.2 | `git grep observing -- backend_ctl/events.py` — 0; журнал, которого задача ждала, влит (`12b2a56bd`) |
| lifecycle-stop-ownership: приёмка фазы ProcessManager у `cto` | 4.6 | вердикта приёмки 6а в `docs/reviews` и `docs/reports` не нашёл; C-64/65/66/79 закрыты 11-02 (`b5ec5e1bc`); открыты решения владельца по C-82 |

Срез 0 (0.1–0.13) влит: проверил, что `b19437fdb`, `51a2e2279`, `b9962e759`, `0cf7da2ba`, `a0aa28ae9`, `3815a5849` — предки `main`; остальные хэши
диапазонов из плана по одному не проверял, ветка влита целиком.
Других задач для 1.0 в этих планах нет: `release-1.0` и планы робота ссылаются из группы C только на `gui-constructor` 1.0 и 1.5 (пакет `robot.*`, Ф6 — это 2.0, строка 32).
Из 2.0-задач signal-contracts ни одна не стоит в зависимостях 1.0-строк ORDER.

## 4. Дубли и слияния

1. **gui-constructor + gui-service + frontend-constructor** — один трек «GUI 2.0». Пересечения: gui-service 1.4 и 3.1 (`GuiAppSpec`, N `RemoteGuiRuntime`, реестр подключений)
   прямо ссылаются на gui-constructor 1.3, 2.1, 3.1 и дублируют их по смыслу; frontend-constructor T4.1–T4.6 уже сняты в пользу gui-constructor (superseded 8).
   Названия `GuiHostRuntime`, `ConnectionRegistry`, `GuiAppSpec`, `KnobAddress`, `FrameHub`, `WidgetContext` в `*.py` — 0 попаданий: ничего не сделано.
   Предложение: слить в `gui-constructor`, задачи gui-service (1.4, 1b.3, 3.1, 3.3) перенести как фазу «удалённый Пульт».
2. **signal-contracts 3.10 (метрики в OTel) и otel-export** — одна цель, `Services/otel_export/mapping.py` в обоих. Оставить один дом, второй сослать.
3. **signal-contracts 1.2 и framework-architecture-rework 2.1** — таблица «глагол → смысл»: решение владельца В-2 (2026-11-21) уже отдало её в signal-contracts 1.2; в framework 2.1 остаётся только пометка.
4. **signal-contracts 1.9 и transport-single-policy 4.8** — отчёт о мощности; в 1.9 написано «экстраполяция — 4.8b», то есть границу провели. Дубля нет, но оба в 2.0 и заморожены вместе.
5. **gui-service 2.2 (PSK-токен вне localhost) и signal-contracts 0.12b** — токен локального порта сделан (0.12b, влит); у gui-service остаются TLS и правила вне localhost. Уточнить текст 2.2.
6. **framework-architecture-rework 1.4 и `.sentrux/rules.toml`** — линтер границ слоёв: механизм уже есть (другой), задача перекрыта частично. Аналогично 1.5 и 4.4 — `scripts/docs_verify` и `scripts.sync`. Список «что осталось» нужно пересобрать.
7. **lifecycle-stop-ownership** — одна запись в двух видах (`.md` и каталог `tasks/`), скрипт считает два плана с разными числами (4 из 6 и 11 из 17).
8. **memory-rules-delivery 2.2 и memory-tidy** — `BY-MODULE.md` вместо `CRAFT-by-module.md`; memory-tidy (вне моей группы) мог уже сделать это. Не проверял — НЕЯСНО.

## 5. Решения за владельцем

1. Архив: `observability-closure`, `backend-ctl-review-remediation`, `code-reader-sdk`, `lifecycle-owner-scope` — подтвердить.
2. Слить `gui-service` и `frontend-constructor` в `gui-constructor`? И где живёт дубль OTel — `otel-export` или signal-contracts 3.10?
3. `commit-mechanism`: закрыть план, 3.1 (хук склеивает трейлеры) и 3.2 (замер «через неделю», срок был 2026-10-12) вынести в `backlog.md`?
4. `memory-rules-delivery` 0.3: пересчёт повторов 2026-11-10 просрочен на месяц; сделать, закрыть план или оставить FREEZE без срока?
5. `framework-architecture-rework`: DRAFT ред. 3 с августа, решения Ф0 не приняты, база сильно изменилась (27 модулей, Services/Plugins вынесены). Заморозить или переписать?
6. `atlas` 6.0–6.2 («один вход», строка 27b): место в очереди отдано лиду и не решено.
7. `lifecycle-stop-ownership` 4.6: запускать приёмку `cto` сейчас, или она ждёт решений по C-82?
8. Что делать с `transport-single-policy` 5.12 (гейт готовности к линии числами): это критерий приёмки инспекции, но в очереди его нет.

## 6. Что я оставил открытым / ненадёжно

- Не открывал код по каждой из 66 открытых задач signal-contracts. «Живая 2.0» для них держится на плане и метках «2.0»; проверил выборочно 0.14a, 0.15, 4.20 (аудит `audit.py:169-172` всё ещё `except Exception: pass`) — не сделаны.
  Остальные 63 по коду не сверял — вероятность, что часть сделана попутно в других ветках, не исключена.
- `transport-single-policy` 5.8s и 5.8a: коммит `fe16793a9` пишет «зонды 5.8s и 5.8a сняты» — это про Task 5.4, не про сами задачи; сами задачи по git не найдены, но и не опровергнуты — НЕЯСНО.
- gui-service 1b.4 (auth на бэкенде): `Services/auth` есть и свежие коммиты по аудиту входа тоже, но привязана ли сессия оператора к проверке команд — не смотрел. Задача остаётся 2.0, статус НЕЯСНО.
- otel-export 3.1 (in_progress): флаг включения фрагментом топологии не проверял; план в последний раз правили 2026-11-21.
- `lifecycle-stop-ownership` 1.7 (L-8, Ctrl+C): в `defects.md` L-8 открыт; не воспроизводил.
- Хэши «done» проверял только на принадлежность `main`. Задачи done без хэша (signal-contracts 17, lifecycle 15, atlas 10, commit-mechanism 7, transport 5, owner-scope 7) — по строке плана, не по git; для signal-contracts срез 0 подтверждён косвенно (ветка влита).
- Число «≈ 155 открытых» — сумма по статусам скрипта; сам скрипт мог ошибиться в формате строк (например, в `qr-code-reader` 9 superseded).
- В рабочем дереве есть чужие незакоммиченные правки `plans/2026-10-04_atlas/plan.md`, `amendments.md`, `ORDER.md` — читал состояние `HEAD`/файлов как есть; в `ORDER.md` мог читать чужую правку.
- Не разбирал: `device-tree-recipe`, `layer-render`, `pult-control-panel*`, `supervisor-*`, `telemetry-*` и прочие планы вне tier «queue» или группы D.
