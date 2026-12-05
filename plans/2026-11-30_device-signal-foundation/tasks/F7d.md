# Task F7d: поле версии формата реестра и рецепта; опечатка верхнего ключа записи — не молча

- **Level:** Middle+ · **Assignee:** developer <!-- lint-language: allow -->
- **Module contract:** impl-only
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F7b (тот же путь причины `config.invalid`). 12 §5: N4 внутри F7б

TASK: F7d — следующая миграция знает формат; `auto_conect` не выбрасывается молча     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: developer
CHAIN: lead(DESIGN) -> you(шаг 0, REDS, GREEN, break-injection) -> reviewer(express)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0: `git grep -n -E "schema_version|format_version|registry_version|version" -- Services/device_hub/registry multiprocess_framework/modules/recipe`
  (12 §9: «0 строк», слабая проверка) — вывод в отчёт; найдено иное имя поля — стоп, лиду.
  Д1. `registry/store.py`: файл реестра пишется с `format_version: 1`; чтение: нет ключа -> 1 и одна INFO
      `devices.yaml: format_version нет — читаю как 1`; больше 1 -> отказ загрузки `RegistryIntegrityError` с текстом
      `format_version <n> новее поддержанного 1`.
  Д2. `registry/entry.py` (`:26-90`): неизвестный верхний ключ записи (кроме известных полей `DeviceEntry`) -> проблема
      `unknown_key` в `check_entry` (F7b) и далее по пути прихода записи, как F7b Д3; сегодня выбрасывается молча (12 №3).
  **Одно правило для F7b и F7d (решение 32; вердикт `cto` 2026-12-05 §7):** неизвестный ключ в записи из рецепта — отказ
  подключения; в записи из старого файла реестра — WARNING.
      `device_upsert` — строгий путь (F7b Д3).
  Д3. Рецепт: `format_version` в разделе `devices` рецепта — тем же правилом при извлечении записей (функция извлечения
      рецептных записей, `launch.py:598-602` зовёт её) — только если она в `Services/device_hub`; иначе — строка в отчёт.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/registry/store.py` — Д1
  2. `Services/device_hub/registry/entry.py` — Д2
  3. `Services/device_hub/registry/check.py` — Д2 (функция F7b)
  4. `Services/device_hub/tests/test_format_version.py` — новый
  5. `Services/device_hub/manager.py` — загрузка реестра (по `unknown_key` верхнего ключа — WARNING) и отказ подключения
     для записи из рецепта или `device_upsert`

REDS (predicted red tests, <= 10, `path::test_name`):
  - Services/device_hub/tests/test_format_version.py::test_missing_version_reads_as_1 · ::test_newer_version_refused
  - ::test_written_with_version · ::test_top_level_typo_reported

ACCEPTANCE: реестр без ключа -> загружен, одна INFO с литералом Д1; `format_version: 2` -> `RegistryIntegrityError`, текст
  с `2`; запись `{"id": "r1", "kind": "robot", "auto_conect": true}` -> `check_entry` даёт `unknown_key` по `auto_conect`.
  Та же запись в старом файле реестра -> загружена, одна WARNING; она же в `device_sync_set` -> отказ подключения.
  Инъекция: читать без проверки версии -> `test_newer_version_refused`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests/test_format_version.py Services/device_hub/tests/test_entry.py`

OUT OF SCOPE: миграция самих рецептов (F7c); версия формата рецепта целиком (модуль рецептов — не этот план)
TRAPS: `DeviceEntry` — 67 файлов, 50 тестов (карта кода): поля и конструктор не менять
HANDOFF IN: none
