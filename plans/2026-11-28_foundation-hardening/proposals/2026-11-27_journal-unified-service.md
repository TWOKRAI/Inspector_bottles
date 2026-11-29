# Предложение для `plans/2026-11-27_journal-unified-service/` (полоса журнала)

От: manager, Task 0.1 плана `2026-11-28_foundation-hardening`, 2026-11-29. План не правлю: его ведёт чат журнала; следующая
свободная поправка там — 84 (по `docs/handoffs/2026-11-28_journal-state.md`). Текст ниже — для поправки при разблокировке фазы 4.

## Находка: `job_id` журнала и ключ диска — одно и то же место, сегодня пустое

- Журнал: `job_id` — текстовое поле конверта, «номер задания заказчика» (`design.md:73`), индекс `ix_documents_kind_job_id`
  (`contract-v1.md:859-863`); 4.2 требует, чтобы `robot_io` не снимал `job_id` (`tasks/4.2.md:8`).
- `main` `ae8fc52ea`: `job_id` в коде цепочки — 0 строк (`git grep job_id -- Plugins/io/robot_io Plugins/processing/word_layout
  Services/device_hub/drivers/robot_driver_v2 Plugins/hub/device_hub/plugin.py`). Ключ диска сегодня — `sidecar.track_id`
  (`Plugins/processing/center_crop/plugin.py:189`); `robot_io` прячет букву и ячейку в `_label` и снимает его
  (`robot_io/plugin.py:137-139`, `:237`).
- Значит: это не два ключа, а одно незаполненное поле. Предлагаю: значение `job_id` создаёт word-layout P5a (ключ диска, уникальный
  между перезапусками процесса зрения); журнал его только переносит. Шестого ключа на пути диска не заводить.

## Текст поправки (предложение)

1. **4.2:** «`job_id` — ключ диска из word-layout P5a. Если P5a влита раньше — 4.2 сводится к `origin`/`author`; если 4.2 раньше —
   P5a строится поверх. Один исполнитель на `Plugins/io/robot_io/plugin.py` (порядок: word-layout P6 → 4.1 → P5a/4.2 —
   согласовать с чатом «серво»: файлы `robot_io` и хаба в его границах)». Ключ `job_id` = `"<inc>-<n>"` ставит `word_layout`
   (`plans/word-layout.md` P5a, редакция раунда 2), не `track_id`.
2. **4.1:** «Ответ драйвера на `robot_enqueue_job` — стадия `queued`, не итог. Поздний `outcome` (`done`, `refused`, `lost`) приходит
   из таблицы драйвера R2-A1d по `job_id` и пишется хабом с `ref_seq` допуска. До включения журнала тот же итог идёт состоянием
   устройства (кольцо итогов), путь задания журнал не ждёт (нюанс 2 `ideas-journal.md`)».
3. **Уборка:** записи `device_command` прогона β не попадают под уборку во время прогона (находка В1 ревью Fable: перевод часов
   удалил 100 из 100) — строка в приёмку 1.5f или 1.5i.

## Ограничения порядка для чужих задач (замер `git diff --name-only main...feat/journal-unified-service`, 308 файлов)

- Ветка трогает `backend_ctl/driver.py`, `events.py`, `overview.py`, `mcp_tools.py`: Б1 (часть `devices.*`), Б2, Б5 из
  `ideas.md` — после слияния журнала.
- Не трогает `state_store_manager.py`, `backend_ctl/audit.py`, `robot_io`, `word_layout`, `Plugins/hub/device_hub/plugin.py`.
- Журнал аудита `backend_ctl` как журнал сервиса (`ideas-journal.md`) — 2.0, после 5.3.
