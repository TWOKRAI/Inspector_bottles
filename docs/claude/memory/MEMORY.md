# MEMORY.md — индекс (≤ 8 КБ, грузится в каждую сессию)
Здесь правила, что срабатывают до того, как о них вспомнят, и указатели. Остальное — по триггеру.
Канон — `docs/claude/memory/` (git); локальная папка Claude Code — кэш. Правило уходит в архив, только став механизмом.
Новая сессия: порядок задач — `plans/queue/ORDER.md`, передача — `ls docs/handoffs`, архив — `_archive/INDEX.md`.

## Указатели (читать ПЕРЕД делом)
- [CRAFT-injection](CRAFT-injection.md) — инъекции, «0 красных», «зелёный под заплатой», вакуумные ассерты
- [CRAFT-tests](CRAFT-tests.md) — тест, дублёр, фикстура, сторож; гейт зелёный подозрительно
- [CRAFT-verdict](CRAFT-verdict.md) — вердикт ревью/приёмки, «не может сломаться», живой дефект
- [CRAFT-config-qt](CRAFT-config-qt.md) — конфиг, схемы Pydantic, Qt-виджеты, qt-mcp
- [BY-MODULE](BY-MODULE.md) — уроки по `module:` и первому `mechanism:` (сгенерирован: `search.py --by-module --write`)
- [CRAFT](CRAFT.md) — заглушка-указатель на файлы выше
- [ARCHIVE](ARCHIVE.md) — закрытые треки и перенос 2026-10-04

## 1. Правила на каждую сессию
- qex: сначала `get_indexing_status`, `last_indexed` числом; возраст — в промпт субагента (корневой `CLAUDE.md`)
- Тесты: тестер до кода, инъекция на КАЖДОЕ свойство, ревью запуском (`.claude/CLAUDE.md` «Test authorship»)
- [Ноль наблюдений](feedback_zero_observations_looks_like_a_result.md) — ноль есть результат, когда доказано, что наблюдение шло
- [Ноль красных](feedback_injection_zero_may_mean_the_guards_were_not_collected.md) — база матрицы без `-k`, collected числом
- [Правдоподобное ≠ проверенное](feedback_plausible_is_not_verified.md) — вердикт без вход→выход = совет
- [Об ОТСУТСТВИИ](feedback_an_absence_assertion_needs_a_reachability_check.md) — с парной проверкой достижимости
- [rg/qex слепы к docs/](feedback_root_ignore_whitelist_blinds_root_search.md) — явный путь или git grep; сгенерированное в docs/ — ссылкой
- [Сторож «хоть раз» слеп](feedback_a_guard_that_counts_at_least_once_is_blind.md) — судить поимённо, не суммой
- [Сервер пишет файл в HOME → autouse-изоляция на каталог](feedback_server_file_in_home_needs_dir_autouse_isolation.md) — токен порта; выкл. для живого режима
- [Дублёр верен форме, не протоколу](feedback_a_faithful_fake_still_lacks_the_protocol.md) — одно имя, две двери
- [Чужая сессия в том же дереве](feedback_a_peer_session_shares_the_tree.md) — один писатель, стейджить явные пути
- [commit берёт весь индекс](feedback_commit_takes_the_whole_index.md) — `git add -A` затягивает чужое
- [pre-commit и 2 агента](feedback_precommit_stash_collision_2plus_agents.md) — recovery `git show :path > path`
- [Merge в main](feedback_git_main_merge_hook_traps.md) — `merge: суть` + Why/Layer/Refs; нужен оформленный `/code-review`
- [Субагенты в worktree](feedback_protect_branch_blocks_worktree_subagents.md) — `model` явно; reviewer/tester синхронно
- [RU-вывод и wc врут](feedback_ru_output_encoding_and_wc.md) — cp866, `PYTHONUTF8=1`
- [uv sync сносит необъявленное](feedback_uv_sync_prunes_venv.md) — только `--inexact`
- [Глобальный taskkill](feedback_no_global_taskkill.md) — только TaskStop или PID
- [Апостроф ломает Bash](feedback_bash_tool_unbalanced_quote_breaks_command.md) — скрипты с прозой через Write
- [Хук жив, если проверен настоящим входом](feedback_a_hook_dead_on_windows_by_a_trailing_cr.md) — CR в `read < <(...)`
- [ruff сносит свежий импорт](feedback_ruff_strips_unused_import.md) — импорт и использование одним Edit
- [Посылка плана — гипотеза](feedback_a_plans_premise_expires.md) — блокер воспроизводить, не сверять номера
- [Причина из плана — гипотеза](feedback_the_plans_stated_cause_is_a_hypothesis.md) — симптом верен до числа, причина нет
- [Число без разброса](feedback_a_number_without_spread_across_repeats_is_an_observation.md) — наблюдение, не замер

## 2. Решения владельца (живые)
- [Приоритет — маятник](project_priority_engine_first.md) — порядок в `ORDER.md`
- [Жизненный цикл](project_universal_lifecycle_decision.md) — один scope-владелец подписок, потоков, процессов
- [Framework-first](feedback_framework_first.md) — fix-forward, FREEZE не KILL, меньше слоёв, [конструктор от HMI до SCADA](project_framework_vision_automation_constructor.md), [сигналы PLC/HMI](project_universal_signals.md)
- [PackML и стандарты](project_industrial_standards_packml.md) — состояния по PackML, причины NE 107, стопы IEC 60204-1
- [Флаг закрыт, когда удалён](feedback_flags_must_not_become_crutches.md) — не костыль
- [Ручки наблюдаемости](feedback_observability_knobs_switchable_at_any_boundary_zero_cost_off.md) — вкл/выкл везде, ноль нагрузки выключенной
- [Один пишущий логгер](feedback_one_log_writer.md) — остальное — вид поверх
- [Память одним модулем](project_memory_module_consolidation.md) — фасад, не размазывать
- [Новейшие модели; Haiku 5.5 на простом](feedback_always_latest_models.md) — алиасы тиров; механику — haiku-агенту
- [Стек 2026](reference_tech_stack_2026.md) — сверять при правках стека и зависимостей
- [Полный прогон — перед `main`](feedback_full_suite_only_when_branch_is_ready.md) — по задаче только затронутое
- [Push, кредит, инструменты](project_owner_push_and_tools_decisions.md) — push/PR разрешены после договорённости с сессиями; serena/graphify — сделать полезными
- [Робот как дисплей](project_robot_view_as_display_service.md) — сцена из рецепта, кроп, плавающие дисплеи; сначала бэкенд
- [Ядро управления](project_control_core_vision.md) — одно ядро инструментов, фронты CLI/REPL/MCP, уровни доступа, ворота после фундамента
- [Журнал: действия GUI и откат](project_journal_gui_actions_and_undo.md) — после 1.0; [пересмотр Fable](project_journal_final_fresh_fable_review.md) — когда соберётся; [HTML = план](feedback_journal_page_must_match_plan.md); [права чтения](project_journal_read_access.md) — по роли; [помнит всё](project_journal_records_everything_marked.md)
- [Одна очередь по ключу](project_one_keyed_queue_replace_pm_ready_gate.md) — старый механизм PM убрать, везде KeyedExecutor, не хуже по каждому свойству
- [Пауза исполнителей](project_executor_pause_is_a_developer_mode.md) — режим разработчика, по умолчанию выкл; «Стоп» снимает; 2.0
- [Сначала реестр решений](feedback_check_the_decisions_registry_before_asking.md) — вопросы в плане отстают

## 3. Окружение (Windows)
- [Чёрный кадр = пакет 8164](reference_camera_jumbo_packet_size_black_frame.md) — читать `GevSCPSPacketSize` первым; в рецепте 1500
- [venv держит MCP](project_venv_locked_by_mcp.md) — закрыть VS Code перед переустановкой пакетов
- [CUDA torch cu124](project_cuda_torch_setup.md) — PyPI даёт +cpu
- [Стек Win+Jetson](project_py312_torch212_cu132_stack.md) — py3.12, torch 2.12.0 cu132, JP 7.2.2; 3.14 отложен
- [monotonic 15.6 мс](project_monotonic_resolution_windows.md) — разности меньше 100 мс — на сетку
- [Молчаливый откат прячет сломанный tar](feedback_a_silent_fallback_hides_a_tool_that_always_fails.md) — `tar -x -f -` + `cwd`, откат в stderr
- [Копия репо под стенд](feedback_stand_code_copy_long_paths_and_rm_in_chain.md) — только нужные папки (MAX_PATH); `rm -rf` в цепочке рушит всю
- [qex runbook](feedback_qex_full_rebuild_runbook.md) — полный реиндекс; [модель по платформам](project_qex_model.md)
- [graphify MCP](project_graphify_mcp_setup.md) — `uv tool install --with mcp`
- [Запуск qt-mcp](reference_qt_mcp_launch.md) — зонд только с env
- [Карта Modbus Delta DCS](reference_delta_dcs_modbus_address_map.md) — есть Excel с адресами; не искать регистры опытом
- [GUI-стенд боевым входом](project_gui_stand_production_entry_only.md) — `INSPECTOR_GUI_UNATTENDED=1`
- [Бэкенд через backend_ctl](feedback_backend_ctl_for_agents.md) — не GUI, не qt-mcp

- [macOS: слушатель порта — spawn-потомок](feedback_macos_port_listener_is_a_spawn_child_fakes_hide_it.md) — фейк зелёный, стенд отказал; lsof → ppid

## 4. Как писать
Урок = ловушка + замер (вход→выход) + триггер; теги `module:` и `mechanism:` во frontmatter; `/core:memory:remember` (только лид; субагент — блок MEMORY LESSON, project-rules §8).
Состояние плана — в plan.md, не сюда. Поиск (все уроки, и ролей тоже): `python scripts/memory/search.py <3-5 слов> [--module id] [--mechanism id]`; словарь механизмов — `TAGS.yaml`.
- [Робот: один фундамент](project_robot_driver_one_foundation_many_vendors.md) — Delta SCARA только первая реализация; KUKA, Fanuc и др. без переписывания ядра
- [Ревью прошивки робота отложено](project_robot_fw_opus_review_after_stop_servo_merge.md) — Opus после слияния с полосой «стоп и серво»; кода фазы B до него нет
