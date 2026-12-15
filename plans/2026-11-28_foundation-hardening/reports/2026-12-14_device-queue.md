# Независимая приёмка взаимодействия устройств · 14.12.2026

Рабочая копия `.claude/worktrees/pair-red`, ветка `feat/r2-a1d-p5a`. На входе 13 задач. Первая пара принята, промежуточный остаток 11. К концу проверки принято 9, осталось 4. F9 входит в 4.1. Дополнительные исправления не увеличивают счётчик. Указана приёмка в ветке. Слияния с main и запуска физического оборудования или живого backend_ctl не было.

**Обновление после продолжения 14.12.2026.** В [журнале интеграции](../../../docs/sessions/2026-12-14_line-sim-integration.md) дополнительно приняты 0.14b и 0.15. Итог по этой очереди **11 из 13**, открыты F7a и 2.15e. Ниже сохранён состав прежней проверки. Вся первая поставка и весь выпуск учитываются отдельно в [сводке](../../../docs/reports/2026-12-14_release-1.0-remaining.md).

## Что принято

| Задача | Реализация | Основание |
|---|---|---|
| R2-A1d | `26dd762cd` | [Матрица 1–7 и три независимых ревью](2026-12-14_pair-approved.md). Дополнительная проверка отписки в `e85ec765b` |
| P5a | `26dd762cd` | [Резерв, DONE и удержание](2026-12-14_pair-approved.md). Совместная поставка с R2-A1d |
| LK1 | `098cc7298` | [Единые состояния связи](../../2026-11-30_device-signal-foundation/tasks/LK1.result.md) |
| 4.1 с F9 | `2db95e45f` | [Журнал допуска и исхода](../../2026-11-27_journal-unified-service/tasks/4.1.result.md). Ветка 37ff1d8b7 целиком не переносилась. Ключ сохранён, queued не завершает операцию |
| 0.14a | `8ad72a8d4` | [Возраст измерения](../../2026-11-21_observability-signal-contracts/tasks/0.14a.result.md) |
| 4.4 | `bbd32276b` | [Переходы связи](../../2026-11-27_journal-unified-service/tasks/4.4.result.md) |
| N7 | `f36091586` | [Условия драйверов](../../2026-11-30_device-signal-foundation/tasks/N7.result.md). При неподтверждённом возврате START закрыт. После unknown требуется сверка |
| 2.15b | `46c5aeec0` | [Кнопки по данным устройств](../../2026-10-27_system-run-state/tasks/2.15b.result.md). Устаревший ответ не разрешает повтор чужой команды |
| 2.15d | `cde1810a9` | [Действие пуска](../../2026-10-27_system-run-state/tasks/2.15d.result.md). [Шаг 7](../../2026-10-27_system-run-state/tasks/2.4.result.md), 3 прогона «МИР», 9 принятых заданий, 9 DONE, 0 отказов серво. Отдельно проверен запрет действия с автозапуском |

## Открыто и что делать дальше

| Задача | Состояние | Что требуется |
|---|---|---|
| [0.14b](../../2026-11-21_observability-signal-contracts/tasks/0.14b.result.md) | На приёмке, `3dae808f8` и `c2214e59c` | Подтвердить реальный сигнал свежести через BackendHarness по BCTL-ADR-007 |
| [0.15](../../2026-11-21_observability-signal-contracts/tasks/0.15.result.md) | На приёмке, `50bd63bf0` | Показать ненулевой сигнал подписки в живом harness_smoke по тому же правилу. Для обеих проверок нужен снятый владельцем запрет живого backend_ctl |
| [F7a](../../2026-11-30_device-signal-foundation/tasks/F7a.result.md) | В разработке, ограниченный стенд `bf6089fe8` принят | Проверены потеря владельца, два маршрута, смешанный набор, активация в паузе через GUI и откат. Нужны сверка заданий после неопределённого исхода и эксплуатационная приёмка. [Журнал продолжения](../../../docs/sessions/2026-12-14_device-recovery.md) |
| [2.15e](../../2026-10-27_system-run-state/tasks/2.15e.md) | Ожидает зависимостей | Писать README, STATUS и ADR по принятой реализации F7a в main после согласованного слияния |

[Решение 40](../../queue/decisions.md) отражает выбор владельца по 8б и делегированные решения по 6 и 8в. Обычная смена рецепта во время работы остаётся запрещённой. Выход из удержания P7 отдельно требует решения об очистке и последней поздней укладке. Это не условие приёмки первой пары.

## Контроль версии

- База работы `ca4c713a9`, исходное проверенное дерево `a21937a24f4b1fba11b141d829b0344463be7262`. В основной копии main осталась на `a31ac34c0`. Планы, отчёты и журнал сохранены в ветке кода отдельными коммитами. Индекс основной копии не менялся.
- На момент прогона 17 локальных коммитов над базой работы. Проверенный код `e85ec765b2bfd43963f89ec292f3f73ae734cc0d`, дерево `3c1c3c18e0de77f6771edbfa9a365df88c0dec85`. git diff --check от базы чист. Хуки и pre_report_gate пройдены.
- Итоговая выборка на этом HEAD дала **1238 passed**, 54 предупреждения, 89,64 с. G3 и G4 равны нулю. Выборки из предыдущих отчётов пересекаются и не суммируются. Полного прогона всего репозитория не было.
- atlas check из pair-red дал 0 новых blocking, 0 warning, 9 info COMMIT_WITHOUT_DONE. Планы в рабочей копии старше актуальных в корне. Для F7a, 0.14b, 0.15 и родительской 2.15 завершение ещё не заявлено.
- Sentrux проверил 9 из 46 правил. На входе и на выходе две группы нарушений. Глубина 0,4444 при минимуме 0,53 и четыре исходных файла с fan-out выше 15. На выходе это robot_driver_v2/ops.py, robot_driver_v2/driver.py, test_command_origin.py и test_r2s1d_hazards.py. Сигнал 6608 → 6605. Полная архитектурная проверка не заявляется.

### Воспроизведение итоговой выборки в pair-red

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:BACKEND_CTL = '0'
& ../../../.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -q --tb=short --disable-warnings -rs -n 3 --dist=loadfile `
  Plugins/processing/word_layout/tests `
  Plugins/io/robot_io/tests `
  Services/device_hub/tests/test_v2_job_outcomes.py `
  Services/device_hub/tests/test_recipe_settings.py `
  Services/device_hub/tests/test_run_start_action.py `
  Plugins/hub/device_hub/tests/test_readiness_run_start_action.py `
  multiprocess_prototype/backend/tests/test_launch_run_start_autostart.py `
  Plugins/hub/device_hub/tests/test_driver_conditions.py `
  Plugins/hub/device_hub/tests/test_resume_run_start.py `
  Services/device_hub/tests/test_no_private_driver_state.py `
  Plugins/hub/device_hub/tests/test_readiness_servo.py `
  Plugins/hub/device_hub/tests/test_readiness_servo_hazards.py `
  Plugins/hub/device_hub/tests/test_readiness_keep_latch.py `
  Services/device_hub/tests/test_park_keep_servo.py `
  Services/device_hub/tests/test_park_keep_servo_hazards.py `
  Services/device_hub/tests/test_park_keep_strict_latch.py `
  multiprocess_prototype/frontend/widgets/chrome/tests `
  multiprocess_prototype/frontend/bridge/tests/test_process_manager_proxy_run.py `
  multiprocess_prototype/frontend/tests/test_main_window_run_control.py `
  multiprocess_framework/modules/process_module/tests/test_process_root_acceptance.py `
  multiprocess_framework/modules/process_module/tests/test_process_root_hazards.py `
  multiprocess_framework/modules/process_module/tests/test_run_watcher_hazards.py `
  multiprocess_framework/modules/process_module/tests/test_process_module.py `
  multiprocess_framework/modules/worker_module/tests/test_worker_manager.py `
  Plugins/hub/device_hub/tests/test_operation_journal.py `
  Plugins/hub/device_hub/tests/test_operation_publisher.py `
  Plugins/hub/device_hub/tests/test_link_journal.py `
  Plugins/hub/device_hub/tests/test_command_journal.py `
  Plugins/hub/device_hub/tests/test_command_journal_blind.py `
  Plugins/hub/device_hub/tests/test_async_outcomes.py `
  Plugins/hub/device_hub/tests/test_device_hub_plugin.py
```
