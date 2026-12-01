---
date: 2026-12-01
topic: полоса «Журнал» — стадия 0 задач 1.5a, 1.5i, 1.5j параллельно
machine: Windows
branch: feat/journal-unified-service
---

# Передача: 1.5a, 1.5i, 1.5j на стадии 0

Правила и границы — `docs/handoffs/2026-12-01_journal-stage2-merged.md`, действуют без изменений. Решения владельца 12-01
о защите маршрутов и параллельной работе — `plans/2026-11-27_journal-unified-service/decisions.md`.

Кода продукта не менялось. `main` = `12b2a56bd`, не отправлен.

## Деревья

| Дерево (`.claude/worktrees/`) | Ветка | HEAD | Незакоммиченное |
|---|---|---|---|
| `journal` | `feat/journal-unified-service` | `88b608a67` + эта передача | нет |
| `journal-t15a` | `feat/journal-protection` | `88b608a67` | нет |
| `journal-t15i` | `feat/journal-sweeper` | `88b608a67` | `tasks/1.5i.md`, `contract/retention.md` |
| `journal-t15j` | `feat/journal-losses` | `88b608a67` | `tasks/1.5j.md`, `contract/diagnostics.md`, `contract/write.md` |

Слияние в ветку журнала: 1.5a → 1.5i → 1.5j, конфликты решает автор более поздней задачи. 1.5m ждёт 1.5a.

## Помощники

| Работа | agentId | Состояние на момент записи |
|---|---|---|
| 1.5a, дельта-ревью стадии 0 (звать на раунд 2) | `a933af83d05d61060` | CHANGES REQUESTED |
| 1.5i, проект (вероятный исполнитель) | `a80f9b48ea84e1ccf` | правит по вердикту |
| 1.5i, ревью стадии 0 (звать на раунд 2) | `a9e330d5425f11dce` | CHANGES REQUESTED, 10 пунктов, все приняты |
| 1.5j, проект (вероятный исполнитель) | `a189de8d5d2954854` | готов |
| 1.5j, ревью стадии 0 | `ad4ea6e26b839538e` | идёт |

## 1.5a: находки дельта-ревью (на `88b608a67`)

Поправка 97 согласована. Найдено в старой части:

1. [blocker] Рецепт `{config: {storages: null|[]|"x"}}` → `make_journal_sink` бросает `ValueError … 'storages' пуст`,
   плоскости журналов нет. Правка: `storages` в список «не словарь» раздела «Структура секции»; плечо литерала 4:
   `storages: null` → строка `""/storages`, хранилища из L1, журнал собран.
2. [blocker] Рецепт `{journals: {user_action: {queue: 10**20}}}` (или новый журнал с `queue: 2**63`) → `OverflowError`,
   падает весь журнал. Правка (`journal.py`): негодный `queue` → умолчание, `passport_bad_values` +1; литерал: журнал
   собран, `passport("user_action")["queue"] == 1024`, `passport_bad_values == 1`; плюс RED.
3. [blocker] Рецепт `{commands: {unknown: "device_command"}}` заливает защищённый журнал; при лимите 5 вытеснен
   `robot_stop` (в бою лимит 500 000). `default` и `routes.x` в защищённый тоже принимаются. Правило: слой выше L1 не
   делает защищённый журнал НОВОЙ целью отказов — значение `commands.default|unknown|routes.<c>`, равное имени из
   `protected_floor` и отличное от L1 по тому же пути, отбрасывается (берётся L1; отсутствующий ключ не появляется),
   строка `{"journal": <защищённый>, "field": <путь>, "layer": "recipe", "kind": "invalid"}`; то же, когда пустой
   `commands.unknown` переводит неизвестные из незащищённой цели L1 в защищённый `default`.
   - Литерал 12 (е): L1 `{default: command_refusal, unknown: user_action}`, рецепт
     `{commands: {default: audit, unknown: device_command, routes: {x: device_command}}}` → `default` и `unknown` из L1,
     `routes.x` нет; строки `audit/commands.default/invalid`, `device_command/commands.unknown/invalid`,
     `device_command/commands.routes.x/invalid`.
   - (ж): L1 `{default: device_command, unknown: user_action}`, рецепт `{commands: {unknown: ""}}` →
     `unknown == "user_action"`, строка `device_command/commands.unknown/invalid`.
4. REDS: `test_recipe_cannot_move_unknown_or_replace_commands` — 12 (а), (б), (д), (е), (ж);
   `test_recipe_route_cannot_leave_protected_default` — 12 (в), (г) и контроль.
5. FILES, пункт 2: меняется и докстрока `IJournal.command_observer` (`interfaces.py:808-812`).
6. `protection.md`: «`commands_floor[c]` читается как значение `commands.routes` (`false` и `""` — «не писать»,
   `command_route_off` +1)»; TRAPS: защищённой может быть только цель-`str` (нехешируемый `tag` в `in protected_floor`
   бросит `TypeError`, который проглатывается).

Без задачи: `journals()["commands"]` показывает проигнорированный маршрут без лога; `author_verifier` берётся не только
из L1; `after-1.0.md:38-39` — устаревшее определение цели reconfigure (для 1.5d).

### Вопросы владельцу по 1.5a — ОТВЕТА НЕТ

| | Вопрос | Совет |
|---|---|---|
| А | Находки 1 и 2 чинить в 1.5a (несколько строк; иначе пропадают все защищённые журналы) | да |
| Б | Запретить рецепту делать защищённый журнал новой целью отказов (цена: отказы в `audit` и `device_command` направляет только `system.yaml`; метки из кода не затронуты) | да |
| В | `author_verifier` брать только из настроек приложения | да |
| Г | Проигнорированный маршрут рецепта — одна строка лога на команду | да |

Находки 4–6 принял лид. После «да»: поправка 98 → тот же ревьюер → слепой тестер.

## 1.5i: вердикт стадии 0 и что отправлено автору

Все 10 пунктов ревью приняты (текст — в сообщении автору; пробы в scratchpad `r15i\`). Главное: хозяин с чужой ревизией
конфига останавливал уборку новых журналов; поток из `wire_document_sink` ломал 3 теста; срок `sync` не действовал на
замок имени; возможны два хозяина. Лид добавил: сравнить аренду с «меткой последней уборки» (меньше слоёв), замерить
удаление 500 000 строк на временной базе, проверить бюджет остановки процесса.

Вопросы владельцу (до ответа автора — черновик): срок ожидания `sync` 2 с (совет — да); наибольший разрыв уборки при
убитом хозяине до 3 ч (совет — принять; число может измениться).

## 1.5j: проект

Воспроизведено: 50 записей в очереди, `close(2.0)` → `lost 50`, потом все 50 легли в базу; запись и в `written`, и в
`lost` 348 из 1500; `NullJournal`: 5 записей, `status_report()["lost"] == 0`. Решение: корзина `inflight_on_close` в
`BatchDrainWorker`, счёт `NullJournal` — в `documents.without_sink`. Тексты — в незакоммиченных карточке и контракте.

Вопросы владельцу (после вердикта): (1) записи `NullJournal` до `wire_document_sink` видны только в `status_report()`
(совет — принять); (2) `otel_export` не печатает `inflight_on_close` (совет — отдельная маленькая задача, нужно «да»);
(3) текст в окне «Сервисы» «не пишет: журнал процесса «p1» закрыт; в полёте на закрытии 50» (совет — принять).

## Следующий шаг

1. Принять вердикт 1.5j; правки — тому же автору проекта.
2. Принять переделку 1.5i; раунд 2 — тому же ревьюеру.
3. Собрать вопросы 1.5i и 1.5j одним списком владельцу.
4. По каждой задаче после APPROVED: строка в `amendments.md`, `plans_ledger.py amend` (по разрешению), commit.
   Между тремя деревьями возможны конфликты `contract.lock` и `amendments.md`. `plans_ledger status` в `journal-t15i`
   показывает `CONTRACT_DRIFT` до `amend`.
5. 1.5a: ждать ответ на А–Г. Тестеров 1.5i и 1.5j не запускать до закрытия стадии 0.
