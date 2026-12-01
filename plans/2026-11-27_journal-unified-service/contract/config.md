# Паспорт и конфиг

Паспорт журнала, секция `observability.documents.config`, фабрика, каталог `journals()`, `config_rev`, старая форма конфига. Публикация политики - `seam.md`.

## Умолчания паспорта и конфига

Источник: основа; поправки 6, 13, 49, 54, 62, 66, 78, 86.

- Умолчания `JournalPassport`: `title`="", `storage`="" (значит `default_storage`), `delivery`="sync", `queue`=1024,
  `retry`=3, `retention_sec`=None, `cap_rows`=None, `columns`=[], `events`=[], `protected`=False, `enabled`=True,
  `exclude_ops`=[], `collapse_events`=[], `collapse_sec`=60.0 (`write.md`). `JournalSinkConfig`: `default_storage`="", `storages`={}, `journals`={}.

Остальные ключи секции (`documents.config`):

| Ключ | Где описан |
|---|---|
| `author_verifier` | `protection.md` |
| `node` | `envelope.md` |
| `commands` | `commands.md` |
| `groups`, `classify` | `groups.md` |
| `allow_protected_lowering`, `protected_floor`, `commands_floor`, `rejected_overrides` | `protection.md` |
| `clock_gap_max_sec` | `retention.md` |
| `ts_past_max_sec`, `ts_future_max_sec`, `undeclared` | `write.md` |

## Паспорт и свойства по имени

Источник: основа.

- `passport(journal)` → dict всех полей паспорта; неизвестный журнал → умолчания. `capabilities(journal)` → от его хранилища.

## Фабрика журнала и хранилищ

Источник: основа.

- `make_journal_sink(config)` бросает `ValueError` только если `storages` пуст (в том числе `{}`) или `default_storage` не из
  него. Фреймворк тогда пишет WARNING и плоскость не поднимает. Старая форма `{db_path, ...}` - раздел «Старая форма конфига».
- Отказ одного не выключает остальные. `storage` паспорта не из `storages` → `default_storage` и строка лога. Фабрика
  не-default хранилища бросила → его журналы отказывают (`append` → `False`, `lost_sink` +1), остальные работают, строка
  лога. Бросила фабрика default-хранилища → исключение выходит из `make_journal_sink`.
- Хранилище: `storages.<имя> = {"factory": "модуль:атрибут", "config": {}}`, разбор `resolve_factory` фреймворка
  (`observability_wiring.py:1220`); вызов `factory(config) -> IJournalStorage`. Память:
  `Services.journal.memory_storage:make`; тест подставляет своё так же (`Services.journal.tests.<модуль>:make_x`).

## Разбор паспорта по полю

Источник: поправки 2, 4, 14, 16, 54.

**Паспорт: разбор по полю (1.1b).** Негодное значение сбрасывает к умолчанию **только своё поле** (выключенный журнал не
включается): `passport_bad_values` +1, строка лога «журнал.поле» без значения. Негодны: не тот тип, `bool` вместо числа,
`retention_sec < 0`, `cap_rows < 0`, `queue < 1`, `retry < 0`. `0` сохраняет смысл (`retention_sec=0` — удалить всё с
`ts < now`; `cap_rows=0` — не оставить ни одной); `None` — без срока / без потолка. Неизвестный ключ на сборке — счётчик, лог и
имя в `journals()[имя]["unknown_keys"]`; на `reconfigure` — отказ по имени.
- Числа `queue`, `retry`, `retention_sec`, `cap_rows`
проверяются строго (целое для `retention_sec` годно; `bool` и строка негодны); прочие поля — как сегодня. Паспорт не `dict`
и хранилище не из `storages` счётчик `passport_bad_values` не растят.
- Для `queue`, `retry`, `cap_rows` дробное (`5.0`) негодно; `queue: None` и `retry: None` негодны;
  `retention_sec: None` и `cap_rows: None` годны.
- `passport_unknown_keys` считает ключи, не паспорта. Не-строковый ключ в `unknown_keys` — `str(key)`.
- Поля помечены в схеме `FieldMeta(описание, apply=...)` (`data_schema_module`): горячие `PASSPORT_LIVE_FIELDS` = `title,
  columns, events, enabled, exclude_ops, collapse_events, collapse_sec` (`apply="live"`); политика `PASSPORT_POLICY_FIELDS` = `retention_sec, cap_rows`
  (`apply="config"`: действует с публикации политики — запуск и смена топологии; значения `"policy"` в закрытом
  `APPLY_MODES` нет, `field_meta.py:109`); холодные `PASSPORT_RESTART_FIELDS` = `storage, delivery, queue, retry, protected`
  (`apply="restart"`: смена `queue`/`delivery` на живом воркере не делается).
- Новый журнал — одна запись `journals.<имя>`; новое хранилище — одна строка `storages.<имя>.factory`; кода не нужно.
`PASSPORT_LIVE_FIELDS`, `PASSPORT_POLICY_FIELDS`, `PASSPORT_RESTART_FIELDS: tuple[str, ...]`; режим поля читается как
`JournalPassport.get_all_fields_meta()[имя].apply`.

## Каталог `journals()`

Источник: поправки 2, 6, 14, 16, 49, 53, 86.

**Каталог (1.1b).** `IJournal.journals() -> dict`, не бросает: `{"v": 1, "process", "boot", "config_rev": str,
"default_storage": str, "journals": {имя: {"declared": bool, "passport": dict, "storage": str, "capabilities": dict,
"unknown_keys": [str]}}, "storages": {имя: {"factory": str, "status": "ok"|"failed", "shared": bool}}}`. `journals` —
объявленные паспортом (`declared=True`) и увиденные на записи необъявленные (`False`); `""` и ни разу не виденное имя не
входят (`passport("nope")` остаётся умолчанием, отличать — по `journals()`). `NullJournal.journals()` → `{}`.
- `passport(journal)["storage"]`, `journals()[имя]["passport"]["storage"]` и `journals()[имя]["storage"]` — **разрешённое**
  имя хранилища (паспорт не назвал или назвал чужое → `default_storage`). `""` — только умолчание поля в схеме.
- Хранилище, чья фабрика отказала: `storages[имя]["shared"]` = `False`. `capabilities()` хранилища бросил →
  `journals()[имя]["capabilities"]` = `{}`, `shared` = `False`.

Другие ключи ответа и где они описаны:

| Ключ | Где |
|---|---|
| `envelope` | `envelope.md`, «Схема конверта» |
| `commands` | `commands.md`, «Маршрут отказов команд» |
| `groups`, `classify` | `groups.md` |

Права чтения и параметр `q` - `read.md`.

## Ревизия конфига `config_rev`

Источник: поправки 2, 14, 21.

- `config_rev: str` — первые 12 hex `sha256` канонического JSON (`sort_keys=True`) действующего `observability.documents.config`;
  есть в `stats()` и `journals()`. Одинаковый конфиг — одинаковая ревизия в каждом процессе.
- Считает `wiring.py` по `dict`, переданному в `make_journal_sink` (все ключи верхнего уровня): ключи всех
вложенных `dict` → `str`, затем `sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
default=str).encode("utf-8", "replace")).hexdigest()[:12]`. `Journal` получает готовую строку.
- Конфиг не канонизируется → `config_rev` = `""` и строка лога; сборка не бросает.
- `config_rev` — открытый хеш всего конфига журналов, он виден в `stats()`, `journals()` и ответах команд. Секреты в
  `observability.documents.config` (конфиг хранилища, `author_verifier.config`) **не кладут** — только имя переменной
  окружения. Иначе по ревизии можно проверять догадки о слабом пароле.
- `_from_old_form` (старая форма) применяется после `config_revision`: ревизия — по переданному dict.

## Старая форма конфига

Источник: поправки 48, 61.

**Старая форма конфига журнала (1.4b).** Признак: в `config` нет ключа `storages`, есть
`db_path` или `retention_sec`. Результат: `default_storage = "main"`, `storages.main = {"factory":
"Services.documents.wiring:make_journal_storage", "config": {db_path, busy_timeout_sec, dialect, url — какие есть}}`; на каждый
род из `retention_sec` журнал `{"storage": "main", "delivery": "sync", "retention_sec": v}`, где срок читается по пункту ниже (старый стор так понимал 0: «не удалять никогда»; паспорт понимает 0 как «удалить всё»). `protected` — умолчание `False`.
- Срок старой формы читается как у старого стока: `float(v)` для числа и строки. `None`, `bool`, `<= 0`, не число и не
  конечное (`nan`, `inf`) → `None`; не-`None` значение, которое не прочлось (`bool`, мусор, не конечное), даёт строку
  WARNING с именем рода и именем типа, без значения.
- Прочие ключи верхнего уровня переносятся (`node`, `author_verifier`, неизвестные), кроме `db_path`, `url`, `dialect`,
  `busy_timeout_sec`, `retention_sec`, `purge_interval_sec`. `default_storage` — всегда `main`. Явный `journals` кладётся
  поверх построенных по родам: при совпадении имени побеждает явный.

## Старая форма в рецепте поверх приложения

Источник: поправки 71, 72.

  `storage: main`, `delivery: sync`, то есть запись команд на потоке вызывающего в файл вердиктов.
- Если слой приложения после перевода непуст, слой рецепта старой формы меняет только названное в нём:
  `retention_sec.<имя>` → `journals.<имя>.retention_sec` для журнала, объявленного в L1 (прочие поля паспорта не трогаются);
  имени нет в L1 → паспорт, как при переводе (`main`, `sync`). `db_path` и прочие ключи SQL → только
  `storages.main.config.<ключ>` (фабрика прежняя; `main` нет в L1 → хранилище целиком). `default_storage` рецепт старой формы
  не задаёт, пока он есть в L1. Явные `journals` рецепта сливаются как обычно. Пустой L1 — перевод, как раньше.
- Рецепт старой формы: у имени, объявленного в L1, явный паспорт `journals.<имя>` без `retention_sec` не отменяет срок из
  `retention_sec.<имя>` того же рецепта.
- «Слой приложения пуст» — в нём после перевода нет `storages`; тогда рецепт переводится целиком.
- Рецепт только с `retention_sec` поверх L1 без хранилища `main` хранилище не добавляет: новое имя пишется в `default_storage`
  L1 со строкой предупреждения.
- Негодный срок в рецепте старой формы заменяет срок L1 на «без срока» (ошибка в сторону хранения) — как в разделе «Старая форма конфига».
- `resolve_journal_config`: старая форма переводится (`wiring._from_old_form`) ДО слияния и только когда фабрика результата
  (`recipe_l2.factory`, иначе `l1.factory`) — `Services.journal.wiring:make_journal_sink`; при чужой фабрике `config` не
  переводится. `purge_interval_sec` после перевода сохраняется (сам `_from_old_form` его выбрасывает). `None` — пустая секция;
  `resolve_journal_config(None, None) == {}`.
- Проба, из которой взято правило: L1 новой формы, `device_command` — `hot`, `queued`; рецепт `config: {retention_sec: {device_command: 100}}` дал

## Журналы приложения в `system.yaml`

Источник: поправки 49, 54, 70, 83, 86, 94.

**Журнал отказов команд** (строки `system.yaml`):
```yaml
commands: {default: command_refusal}
journals:
  command_refusal: {title: Отказы команд, storage: hot, delivery: queued, queue: 1024,
                    retention_sec: 2592000, cap_rows: 100000, collapse_events: [refuse]}
```
- `system.yaml` (`undeclared: reject`, `ts_past_max_sec: 604800`, `ts_future_max_sec: 300`) и снимки сборки
  — задача 1.5k; литералы 1.5g — в её файле задачи.
- Журнал `command_unknown` - `commands.md`. Колонки паспортов, стартовое дерево групп, снимки сборки - `screen.md`.
