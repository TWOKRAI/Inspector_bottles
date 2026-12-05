# Стенд 1.5m-fix на симуляторе: результат (2026-12-05/06)

Дерево `.claude/worktrees/kimi-journal`, ветка `feat/kimi-journal`, HEAD `fcf7c3be9`. Только симуляторы.
Предсказания — `claude_stand_predictions.md`, не менялись. Код и тесты не менялись, коммитов нет.

## Итог

S1 FAIL (частично), S2 FAIL, S3 PASS, S4 FAIL (частично), S5 PASS, S6 FAIL (частично), S7 не делалось.

Общая причина S1, S2, S4 и части S6: в L1 прототипа у `command_refusal` нет `protected: true`
(`multiprocess_prototype/backend/config/system.yaml:96-97`; у `audit` на `:88` есть). То же в `main`. Предсказания
считают этот журнал защищённым; так он объявлен в тестовом L1 (`Services/journal/tests/test_companion_protection_blind.py:82`).
Это вывод по чтению конфига и по базе S1.

## Адреса (прочитаны до запуска)

| Файл:строка | Значение |
|---|---|
| `multiprocess_prototype/recipes/letter_robot_sim.yaml:76-78` | `robot_main`: `type: tcp`, `host: 127.0.0.1`, `port: 5021`; `vfd_belt` — `bridge: robot_main` |
| `…letter_robot_sim.yaml:144` | `stream_url: http://127.0.0.1:8091/` (`camera_type: stream`) |
| `…letter_robot_sim.yaml:429-431` | `phone`: `host: 0.0.0.0`, `http_port: 8080`, `auto_start: false`. Это адрес прослушивания, не цель; сервер поднимается только при `auto_start` (`Services/phone_gateway/plugin/plugin.py:119-120`) |
| `apps/line_sim/pipeline.yaml:44-45` | Modbus-сим `127.0.0.1:5021` |
| `…pipeline.yaml:165-166`, `:179-181` | `127.0.0.1:8091`, `127.0.0.1:8092`, `mjpeg_url: http://127.0.0.1:8091/` |
| `logs/claude_stand/data/devices.yaml:9` (создан стендом) | `host: 127.0.0.1` |

Перед запуском порты 5021, 8091, 8092, 8765, 8766, 9142 были свободны.

## Команды запуска

Окно: `machine_gate.sh request claude-journal stand 60 …` → `GRANTED until ~00:42`, в конце `release` → `RELEASED`.
`S=$PWD/docs/reports/kimi-2026-12-04/journal/logs/claude_stand`, `V=<главное дерево>/.venv/Scripts/python.exe`,
`G=<главное дерево>/scripts/machine_gate.sh`, `L` — обёртка в scratchpad: `Popen` и запись корневого PID в файл.

```bash
# line_sim (cwd = дерево)
PYTHONUTF8=1 PYTHONPATH=$PWD BACKEND_CTL=1 BACKEND_CTL_PORT=8766 MULTIPROCESS_LOG_DIR=$S/line_logs \
  bash $G heavy claude-journal $V L line.pid $V apps/line_sim/run.py > $S/line_sim.out 2>&1
# прототип, N = 1, 2, 3
PYTHONUTF8=1 PYTHONPATH=$PWD BACKEND_CTL=1 BACKEND_CTL_PORT=8765 INSPECTOR_DATA_DIR=$S/data \
  INSPECTOR_LOG_DIR=$S/logs/runN MULTIPROCESS_LOG_DIR=$S/logs/runN INSPECTOR_AUTH_USERS_PATH=$S/users.yaml \
  INSPECTOR_PRESENTATION=$PWD/multiprocess_prototype/frontend/presentation.yaml INSPECTOR_GUI_UNATTENDED=1 \
  QT_QPA_PLATFORM=offscreen QT_MCP_PROBE=1 env -u INSPECTOR_MANIFEST -u MULTIPROCESS_MANIFEST \
  bash $G heavy claude-journal $V L proto.pid $V multiprocess_prototype/run.py letter_robot_sim --autostart > $S/proto_runN.out 2>&1
```

Отличия от 2.6: line_sim запущен из этого дерева, а не из cwd главного. Ассеты `data/line_sim` (`letters_ink`,
`belt_tile.png`, `letters_ink_disk.png`) в дереве отсутствовали: скопированы из главного дерева, после стенда удалены.
В `$S/data/models` скопированы три файла модели, `users.yaml` — из `logs/stand26/`. Backend вёлся python-драйвером
`backend_ctl` этого дерева (не MCP).

Прогоны: run1 — без спутника (S1). run2 — спутник до старта (S2, S3), на ходу S4, S5, S6. run3 — дополнительный, вне
предсказаний (E1). Спутник `multiprocess_prototype/recipes/letter_robot_sim.observability.yaml` до стенда не
существовал и в git не был; после стенда удалён. Копии вариантов: `logs/claude_stand/raw/companion_*.yaml`.

## Результаты

Сырые ответы: `logs/claude_stand/raw/`; выписка — `logs/claude_stand_extract/` (ответы introspect, journals и reload
в ней урезаны, поле `trimmed_from`).

| № | Вход | Предсказано | Получено (литералы) | Файл | Итог |
|---|---|---|---|---|---|
| S1 | старт без спутника | у `devices` и `ProcessManager` нет `overlay_dropped`; `command_refusal` защищён; база строк | У обоих ключа `overlay_dropped` нет; база: `rejected_overrides = []` (0 строк), `policy_rejected 0`, `config_rev 58d771b26979`, storages `policy_current true`. Защищены `verdict, audit, auth_audit, device_command`; **`command_refusal protected=false`** (и `user_action`, `command_unknown`) | `s1_introspect_*`, `s1_journals_*` | **FAIL** (защита `command_refusal`); остальное совпало |
| S2 | спутник до старта: `devices … command_refusal.protected: false` | журнал защищён; +1 строка `unprotect`; 1 строка лога | `command_refusal protected=false`; `rejected_overrides = []` (+0); `policy_rejected 0`; строк `отказ слоя` в логе `devices` после старта — 0. `config_rev` стал `1a5d3ba3d066` (спутник прочитан) | `s23_introspect_devices`, `s23_journals_devices` | **FAIL** |
| S3 | спутник до старта: `ProcessManager.documents.factory: ""` | приёмник собран и защищён; строка `factory/companion/invalid` | `declared true`, нет `sink_error` и `overlay_dropped`; `rejected_overrides = [{"journal":"","field":"factory","layer":"companion","kind":"invalid"}]`, `policy_rejected 1`; в логе одна строка (`logs/run2/ProcessManager/system.log:1`). Защищённые — те же четыре, что в S1 | `s23_introspect_ProcessManager`, `s23_journals_ProcessManager` | **PASS** («защищён» = как база S1; `command_refusal` не защищён и в базе) |
| S4 | `devices`: `robot_point_list` без ключа и неизвестная команда | запись в защищённом журнале, читается `journal op=read` | `key_missing` → одна запись в `command_refusal` (`op=robot_point_list`, `origin=backend_ctl`, `group=devices`, `lost false`, `dropped 0`); читается командой `journal.read` и `run_journal(op=read)`. Неизвестная → `command_unknown`, `unknown_command`. `flush`: `written 2, lost 0`. **Журнал не защищён** | `s4_*` | **FAIL** (слово «защищённом»); запись и чтение совпали |
| S5 | на ходу: в спутник `devices` добавлено `audit.protected: false`; `config.reload {"observability_recipe_reload": true}` | `documents_rejected` слоя `companion`; приёмник не пересобран; журнал защищён | `success true`, `documents_rejected = [{"journal":"audit","field":"protected","layer":"companion","kind":"unprotect"}]`; `boot 72f8068045a2479eacd402813176f5a5` и `config_rev 1a5d3ba3d066` те же; `command_refusal written 1`, `command_unknown written 1` сохранены; `audit protected=true`. Строк лога на одну правку — 3 (см. ниже) | `s5_introspect_before/after`, `s5_reload`, `s5_journals_after` | **PASS** |
| S6 | на ходу: `devices.commands.observe: false` в спутнике, затем возврат | одна строка `наблюдатели команд выключены` с именами защищённых журналов; `commands.observe=false`; после возврата ключа нет | Отчёт: `commands = {"observe": false, "protected_journals": []}`; после возврата ключа нет. Неизвестная команда `stand15fix_s6_off` в журнал не попала, `stand15fix_s6_on` после возврата попала. **Строк — 3, не одна**: 00:02:24.187 и 00:02:25.269 (за 10 с без команды), 00:02:37.732 (после явной перечитки). **Имён журналов в строке нет** | `s6_*`, `refusal_lines.txt` | **FAIL** (число строк и имена); отчёт, эффект и возврат совпали |
| S7 | вторая страница окна, ячейка «Приборы» | — | не делалось | — | не делалось |

### E1 (дополнительно, не замена S2)

Спутник до старта: `devices … audit.protected: false` (журнал, защищённый в L1). Получено: `audit protected=true`,
`rejected_overrides = [{"journal":"audit","field":"protected","layer":"companion","kind":"unprotect"}]`,
`policy_rejected 1`, ровно одна строка лога (`logs/run3/devices/system.log:1`). Файлы `e1_*`.

## Находки сверх таблицы

1. **Одна правка спутника на ходу применяется несколько раз.** В `logs/run2/devices/system.log` строк `отказ слоя
   companion` — 9 на три правки: `:2-4` (S5, 00:01:15 / :16 / :17), `:5,7,9` (S6 выкл., 00:02:24 / :25 / :37),
   `:11-13` (S6 возврат, 00:02:49 / :50 / :59). Последняя в каждой тройке совпадает с явной перечиткой, две первые
   приходят сами через ~1 с друг от друга. Что это наблюдатель файла и почему он срабатывает дважды — не установлено.
2. **Спутник с секцией `documents` расходит ревизию с политикой хранилища**, даже когда всё в нём отвергнуто:
   `ProcessManager` (S3) `config_rev 8007c8c69bfb`, E1 `2faf396f5f95`, `devices` (S2) `1a5d3ba3d066` при
   `policy_rev 58d771b26979`; у `main` и `hot` `policy_current=false`, `sweep_policy_mismatch 2` (в S1 — `true`, 0).
   По `Services/journal/README.md` уборка тогда берёт больший срок из политики и своего паспорта; на стенде уборка не
   наблюдалась.
3. После перечитки (S5) `stats().rejected_overrides` остался `[]`: отказ перечитки виден только в ответе и в логе
   (приёмник не пересобирается).

## ERROR и WARNING

- `ERROR` и `CRITICAL` в `system.log` процессов всех прогонов и line_sim — не найдено; `errors.log` пуст; в
  `line_sim.out` строк `ERROR` — 0.
- `WARNING` по журналу, документам, наблюдаемости, `robot_io`: только перечисленные строки `отказ слоя companion` и
  `наблюдатели команд выключены` (поиск по тексту сообщения). Прочих не найдено.
- Не по теме, замечены: `logs/run1/camera_0/system.log:2` (preroll: событие готовности не пришло за 10 с);
  `unattended.modal_closed: LoginDialog` у `gui`; `stop summary … not reported/lost: ['gui']` в каждом останове
  прототипа (`proto_run1.out:44`, `proto_run2.out:56`, `proto_run3.out:44`).
- Состояние линии в run1: `not_ready`, причина `robot_main: серво выключено` (`raw/s1_status.json`).

## Останов

Ответы `system_shutdown` дословно (`outcomes` сокращены: у прототипа `gui: terminated`, остальные 10 — `exited`;
у line_sim все 5 — `exited`; полные — `raw/*_shutdown.json`):

| Что | accepted | pm_gone | unconfirmed | elapsed_s | timed_out |
|---|---|---|---|---|---|
| run1 | true | true | [] | 6.672 | false |
| run2 | true | true | [] | 7.359 | false |
| run3 | true | true | [] | 7.219 | false |
| line_sim | true | true | [] | 0.954 | false |

PID деревьев сняты перед остановом (`raw/*_tree_before_stop.txt`), после — проверены поимённо (`raw/*_gone.txt`):
line_sim 8 из 8 нет, run3 14 из 14 нет. run1 и run2: по 13 из 14 нет; «живой» номер — повторная выдача PID самой
проверке (37396 был `python.exe` от 23:57:43, стал `tee.exe` 23:59:31; 35372 был `python.exe` от 23:59:53, стал
`powershell.exe` 00:03:48). Фоновые команды запуска завершились с кодом 0. В конце на шести портах `LISTEN` нет
(остались 5 соединений `TIME_WAIT`). Принудительных остановок не было. line_sim на этот раз вернул `accepted: true`.

## Что осталось открытым / ненадёжно

- Должен ли `command_refusal` быть защищён в приложении — решение лида: либо конфиг, либо предсказания S1/S2/S4/S6
  исходили из тестового L1. S2 в его формулировке на этом конфиге механизм не проверяет.
- Имена защищённых журналов в строке выключения (S6) на конфиге прототипа появиться не могли (цели отказов не
  защищены); сама ветка с именами на стенде не проверена.
- S6 проверен перечиткой на ходу, не стартом с `observe: false`.
- E1 проверяет только `audit` при старте; запись отказа именно в защищённый журнал на стенде не проверена.
- Каждый сценарий — один прогон; повторов нет.
- `data/line_sim` лежал в дереве примерно с 23:55 до 00:09, пока другой агент гонял в нём тесты: тест, зависящий от
  наличия этих ассетов, в это окно мог вести себя иначе.
- Базы журнала созданы не в `$S/data`: относительные `db_path` разрешаются от cwd, записи стенда легли в
  `<дерево>/data/documents.db` и `data/journal_hot.db` (git-игнорируемы, там же записи прежних стендов; чтения
  отбирались по `since`).
- Каталог `logs/claude_stand_extract/` тоже git-игнорируем (`.gitignore:56`, `**/logs/`): в ветку — только `git add -f`.
- Прослушивание порта 8080 (`phone`) через netstat не проверялось.
- Гонки `robot_io` и железо не проверялись.

## Разбор лида (2026-12-06)

1. **FAIL в S1, S2, S4, S6 — ошибка предсказания, а не кода.** Предсказания считали `command_refusal` защищённым,
   как в тестовом L1 приёмки. Ни литералы контракта (`contract/protection.md`, раздел «Литералы тестов защиты»), ни
   `multiprocess_prototype/backend/config/system.yaml` его не защищают; защищены `verdict`, `audit`, `auth_audit`,
   `device_command`. Механизм защиты на стенде показан на `audit`: старт (E1), на ходу (S5), и на пути
   `ProcessManager` (S3, находка 1 ревью). Исходные предсказания не менялись.
2. **Не проверено на стенде:** строка о выключении наблюдателей с именами защищённых журналов (держат тесты). Три
   строки вместо одной следуют из трёх применений одной правки спутника (п.4).
3. **`policy_current=false` и `sweep_policy_mismatch` у процесса с отвергнутой секцией спутника.** По коду: ревизия
   конфига считается по всем ключам, включая `rejected_overrides` (`Services/journal/wiring.py`, `config_revision`).
   Уборка идёт по большему из пределов политики и своего паспорта (`journal.py`, `_stale_limits`), то есть лишнего не
   удаляет; при равных пределах результат тот же. Пропускается только отметка общего прохода (1.5i). Строка в
   предложения для реестра дефектов.
4. **Одна правка спутника даёт три применения** (два сами с интервалом около 1 с и одно по явной перечитке). Причина не
   установлена. Строка в предложения для реестра дефектов.
