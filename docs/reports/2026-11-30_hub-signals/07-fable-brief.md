# Бриф для Fable: условия, действия оператора, хаб приборов

- **Дата:** 2026-11-30. **Дерево:** `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/servo-215`, ветка
  `feat/run-state-2-15-servo-ready`, HEAD `b7969ad01`, в `main` не влита.
- **Что нужно:** вердикт по дизайну до кода. Проверяй запуском и чтением; ниже — только то, на чём дизайн стоит.
- Синтез — `06-synthesis.md`, страница владельцу — `hub-signals.html` (эта папка).

## Вопрос

Как сделать сигналы от индикации до действия оператора универсальными, через framework, на конфиге и в рецепте — и какое
назначение и устройство дать хабу приборов? Рекомендую расширить существующую причину готовности до «условия» с кнопками и
описать все контракты схемами `data_schema`. Нужен вердикт: годится ли это для 1.0 и не нарушает ли твой вердикт 2026-11-26.

## Требования владельца (дословно)

- A) «действие серво должно быть универсальным и надежным и легко передаваться между сервисами внутри прототипа, используя
  фреймворк: роутер менеджер, менеджер сообщений, командный менеджер и т.п. Надо брать на масштабирование, так как таких сигналов
  может быть много и разного рода — от индикации до действия. И всё это должно быть на конфиге и в рецепте.»
- B) «Хаб должен тоже быть на фреймворке… универсальным, взаимодействовать с другими сервисами и с журналом… максимально полезным
  и универсальным, чтоб он не был узкой частью. Определим функциональное назначение этого сервиса… что переделать для лучшей и
  правильной архитектуры. Нарисуй html как сейчас и после.»
- C) «OPC UA, PackML, ROS 2 — это мы будем использовать; надо рассмотреть, как оно ляжет в нашу систему, чем дополнит, что может
  заменить и что мы можем оттуда взять.»
- D) «также скажи, чтобы data_schema использовали»

## Принципы владельца

Framework универсален, прототип расходный; fix forward; FREEZE, не KILL; меньше слоёв строго лучше; компонент подключаемый и
тестируемый, сбой одного не валит соседей; Dict at Boundary (Pydantic внутри); слои framework → Services → Plugins → prototype;
GUI формирует топологию, бэкенд исполняет headless. Приняты: состояния PackML, причины NE 107, стопы IEC 60204-1.

## Факты (сверено чтением в servo-215, если не сказано иное)

1. Причина: ключи `node, severity, reason, source`; NE 107; блокируют `failure`, `check_function`; ≤ 200 символов; ≤ 32 причин —
   `multiprocess_framework/modules/process_module/health/schema.py:100-132`; «лишние ключи не запрещены» — `:140`.
2. Оркестратор оставляет только `severity`, `reason` — `process_module/generic/plugin_orchestrator.py:609-619`; собирает ровно 4
   ключа — `:631-634`; политика узла `readiness: {hold_s, severity}` — `:587-597`, `health/readiness_policy.py:74-120` (работает на парах).
3. PM копирует причины `dict(r)` — `process_manager_module/process/run_state.py:89-97`; «нет отчёта о готовности» по `at` — `:91-94`.
4. `last_fault` — все причины такта входа в `fault`, липко; `acknowledged_at` при `ack`; сброс по START —
   `process_manager_module/process/process_manager_process.py:1137-1153`. Команды PM `process.restart`, `process.relay` — `:1699-1756`.
5. Подпись push хеширует `(node, severity, reason)` — `process_module/heartbeat/process_heartbeat.py:76-94`. Dict в кортеже даст `TypeError`.
6. Поздний GUI: затравка `system.run.status` — `multiprocess_prototype/frontend/widgets/chrome/run_control.py:340-352`; повтор
   подписки — `state_store_module/proxy/state_proxy.py:401-428`.
7. Хаб знает серво: `servo_state` через `getattr`, тексты, `servo_off_running` — `Plugins/hub/device_hub/plugin.py:443-501`;
   степень зависит от `RUNNING` и `_pausing` — `:461-464`.
8. `run_locked_commands` — обёртка обработчика, ответ `{"status": "error", "error": "running"}` — `process_module/plugins/base.py:1835-1846`.
9. Кнопка «Серво ВКЛ» уже есть в пульте рецепта: `ControlSpec source: action` — `Services/control_panel/controls.py:34-76`,
   `multiprocess_prototype/recipes/letter_robot_sim.yaml:466`.
10. Причина в одном процессе, лечение в другом: `camera_service` шлёт `hik_release` в `devices` —
    `Plugins/sources/camera_service/plugin.py:238-266`; причины PM о процессе X лечатся `process.restart` в PM (факт 4).
11. `data_schema`: `SchemaBase` без `extra` (неизвестный ключ молча теряется) — `data_schema_module/core/schema_base.py:56-60`;
    `FieldMeta.apply` live/restart/config — `core/field_meta.py:109, 313`; `SchemaRegistry.register` — `registry/schema_registry.py:66`;
    `refusal_text` — `core/schema_mixin.py:354`; `VersionManager` — история документа, не миграция — `versioning/version_manager.py:60-286`;
    `build_form_for_schema` не определён (только комментарии `field_meta.py:197, 201, 267`); форма из схемы — `ParamsForm`,
    только плоские поля — `frontend_module/widgets/entity_editor/params_form.py:1-10, 107`.
12. Журнал (ветка `feat/journal-unified-service`, `0769b2914`, не влита): `EnvelopeV1(SchemaBase)` — `Services/journal/interfaces.py:30`;
    отказы до обработчика пишет наблюдатель `CommandManager`, внутри — владелец команды (Д17 `design.md:448-468`); журнала `system.run.*`
    в 1.0 нет (`design.md:380`); класс журнала в `Services/device_hub` отвергнут (`design.md:29`).
13. Атлас: на хабе открыты `device-tree-recipe` B2 (мост раньше носителя в `device_sync_set`, `plans/device-tree-recipe.md:245`),
    `robot-protocol-v2` (13 задач), `system-run-state` (7).
14. Из отчётов (сам не сверял): нет прав на команды на бэкенде (01 §2.3); C-136 — `device_sync_set` не применяет новые `params` (02 §5.7);
    команды приборов исполняются на потоке приёма (02 §5.1); вердикт CTO 11-26 (02 §6.2).

## Рекомендованный дизайн (А+)

- **Условие** = причина готовности + необязательные `code` (стабильный, `[a-z0-9_.]` ≤ 64), `subject` (про что), `actions` (0–3).
- **Действие** = `{label, target, command, args}`. `target` — имя процесса; нет — процесс из `node`. `args` — скаляры, ≤ 8.
  На кнопку годится только команда с меткой `metadata.operator_action`.
- **Схемы `data_schema`:** `Condition`, `OperatorAction`, `ReadinessPolicy`/`CodePolicy`, `params` по виду прибора (в `SchemaRegistry`,
  `FieldMeta.apply` для C-136), модели аргументов `OpSpec`; журнал — существующий `EnvelopeV1`. Все с `extra="forbid"`. Через
  границу — `model_dump()`/`model_validate()`.
- **Что закрывает:** негодное условие → `failure` (как сейчас); негодное действие → снято, условие остаётся; негодная политика → `failure`
  `source: config`; негодные `params` → прибор не подключается.
- **Рецепт:** `readiness.codes.<code>: {running, text, actions}` под существующим ключом узла. `running:` заменяет `servo_off_running`.
- **Проверка ссылки:** свой процесс — оркестратор (команда, метка, запертый список); чужой — каталог GUI до показа и `CommandManager`
  цели при исполнении.
- **Исполнение:** кнопка шлёт обычную команду путём пульта; нового канала нет. Журнал видит отказы до обработчика и `device_command` хаба.
- **Хаб:** владелец связи и жизни командных приборов; условия формулирует драйвер (метод Protocol); один допуск + журнал 4.1;
  `device_sync_set` шлёт оркестратор (C-136 + B2 одной задачей). Не сводка условий (это PM) и не журнал.
- **Не делать в 1.0:** квитирование каждого условия, ветки, shelving, приоритеты, правила «условие → авто-команда», права на бэкенде,
  журнал условий, сервер OPC UA, ROS 2.

## Отвергнутые варианты

- «А-минимум» (отчёт 01): одно действие, только команда своего процесса. Закрывает 1 из 5 случаев описи (06 §1).
- Б: плоскость `signals.*` в state_store + привязки. Новый слой рядом с готовностью; вечные листья умершего плагина; state_store — ярус optional.
- В: описание действий в метаданных команд, рецепт связывает код с командой. Две точки правды; GUI ходит во вторую справку. Метку берём.
- Таблица условий в хабе с квитированием каждого (по образцу OPC UA). Лишний слой; хаб — владелец приборов, а не сводка.
- Хаб на `service_module`/`ServiceHost`: это процесс PM, нет команд, состояния и хуков (02 §3).

## Конфликты

1. Твой вердикт 2026-11-26 (r2, в пересказе 02): «в 1.0 контракт приборов в `Services/device_hub`, нового модуля и правок framework
   нет». А+ правит `health/schema.py`, оркестратор и подпись push. Это не модуль и не контракт приборов — но правка framework.
2. Тот же вердикт: «таблица журнала в хабе». План журнала (11-27, утверждён владельцем): отдельный сервис, класс журнала в хабе отвергнут.
3. Файл `Plugins/hub/device_hub/plugin.py` нужен 2.15 (полоса «серво») и 4.1/4.4 (полоса журнала). Предлагаю: 4.1 + 4.4 раньше выноса серво.
4. Страница журнала v35 и `plan.md` расходятся: счёт (19 против 23 из 38) и условие фазы 4 («ветки Р2 в `main`» против «полоса «серво»»;
   R2-S1 уже в `main` `33793d801`).

## Вопросы

1. Три необязательных ключа в существующей причине готовности — это «новый механизм framework», запрещённый твоим вердиктом в 1.0?
2. Действие в чужой процесс (`target`): хватает проверки каталогом GUI и `CommandManager` цели, или ссылку должен проверять источник или PM?
3. Степень `running:` по коду в политике оркестратора: видит ли оркестратор «идёт `pause()`» так же надёжно, как хаб `_pausing`
   (`plugin.py:461`; `plugin_orchestrator.py` снимок готовности)? Или правило остаётся в драйвере?
4. Подпись push с `code` и командами действий (`args` строкой): цена на 2 Гц × ≤ 32 причины и риск лишних внеочередных heartbeat?
5. Схемы на горячем пути снимка: сохраняет ли `model_dump()` подкласс `str` (риск, описанный в `plugin_orchestrator.py:603-607`)? Нужен ли
   `strict`?
6. Негодные или неизвестные `params` прибора → прибор не подключается. Это меняет правило «ключ подстройки → WARNING и умолчание»
   (`plugin_orchestrator.py:640-642`). Принимаешь?
7. Таблица журнала — в сервисе журнала, курсор хаба — через его API. Подтверждаешь отмену своей формулировки «таблица в хабе»?
8. Порядок: словарь кодов → контракт во framework параллельно с журналом 4.1 + 4.4 → вынос серво и кнопки шапки (2.15b) → 4.2. Видишь
   ли гонку или двух писателей на одном файле?
9. `last_fault` как PackML StopReason (набор причин такта, а не одна первая) — достаточно для 1.0?
10. Отказ `run_locked_commands` внутри обработчика не попадёт в журнал (пишет только наблюдатель «до обработчика»). Принять для 1.0
    или нужен `observe: full` у помеченных команд?

## Обязательное чтение (абсолютные пути)

Отчёты этой задачи (`d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/servo-215/docs/reports/2026-11-30_hub-signals/`):
- `01-framework-mechanisms.md` — механизмы framework, вариант А;
- `02-device-hub.md` — хаб: обязанности, утечки, узкие места;
- `03-signals-and-plans.md`, `03b-plans-and-constraints.md` — опись сигналов, планы, дефекты;
- `04-standards.md`, `05-standards-deep.md` — ISA-18.2, NE 107, PackML, OPC UA Part 9, ROS 2;
- `06-synthesis.md` — синтез и таблица стандартов; `hub-signals.html` — страница владельцу.

Журнал (ветка `feat/journal-unified-service`):
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/docs/diagrams/journal/index.html` — страница плана v35;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/docs/diagrams/journal/review.html` — ревью построенного;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/docs/handoffs/2026-11-29_journal-night-handoff.md`;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/plans/2026-11-27_journal-unified-service/`
  `plan.md`, `design.md` (Д1, конверт, Д13, Д17), `decisions.md`, `amendments.md`, `contract-v1.md` («Дополнения поправки 13»).

Вчера (2026-11-29):
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/docs/sessions/2026-11-29.md` — журнал координатора, вопросы владельцу, C-136;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/docs/handoffs/2026-11-29_foundation-hardening.md`;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/servo-215/docs/handoffs/2026-11-29_servo-R2-S1-merged.md`;
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/servo-215/docs/handoffs/2026-11-29_servo-215-pause.md`.

Планы и код:
- `.../servo-215/plans/2026-10-27_system-run-state/tasks/2.15.md` (контракт хаб ↔ GUI по тексту, `:52-57`), `standards.md` §9.5;
- `.../servo-215/plans/device-tree-recipe.md:243-245` (B2, E1);
- `.../servo-215/multiprocess_framework/modules/data_schema_module/` — `interfaces.py`, `README.md`, `DECISIONS.md` (ADR-DS-008, -010, -011).
- Твой вердикт 11-26: `.claude/worktrees/r2-device-arch/docs/reports/2026-11-26_robot-device-architecture.md` (`:11, 13, 139, 174, 264`).

## Что оставил открытым / ненадёжно

- Ничего не запускал: ни тестов, ни стенда, ни примера схем.
- Факт 14 и вердикт 11-26 — из отчётов, сам не открывал.
- `CommandValidator`, `CommandCatalog`, `on_action_command` (путь кнопки в GUI) — из отчёта 01.
- `review.html` журнала по существу не читал; страницу v35 — выдержками по ключевым словам; `contract-v1.md` — по поиску.
- Размеры шагов в 06 §8 — оценка.
