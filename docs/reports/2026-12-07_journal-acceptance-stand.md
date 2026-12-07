# Стенд приёмки 1.5a / 1.5i / 1.5j на симуляторе (2026-12-07)

Только симуляторы на 127.0.0.1, без железа. Код: `main` (`1e228e618`), отдельное дерево — чтобы записи стенда не легли
в `data/` главного дерева. Прежний стенд — `docs/reports/kimi-2026-12-04/journal/claude_stand_results.md`; после него
`command_refusal` объявлен защищённым (`1603bdb02`).

## Предсказания (записаны и закоммичены до прогона)

| № | Что делаем | Ожидаем |
|---|---|---|
| S1 | старт без файла-спутника | у `devices` и `ProcessManager` `command_refusal protected=true`; защищены также `verdict`, `audit`, `auth_audit`, `device_command`; `rejected_overrides = []`, `policy_rejected 0` |
| S2 | спутник до старта: `devices` снимает защиту `command_refusal` | `protected=true`; одна запись отказа `{journal: command_refusal, field: protected, layer: companion, kind: unprotect}`; `policy_rejected 1`; одна строка лога про отказ слоя после старта |
| S4 | `devices`: `robot_point_list` без ключа и неизвестная команда | одна запись в `command_refusal` (защищённом), одна в `command_unknown`; обе читаются `journal op=read`; `lost 0` |
| S6 | на ходу `devices.commands.observe: false` в спутнике, затем возврат | в отчёте `observe: false` и `protected_journals` содержит `command_refusal`; строка лога называет этот журнал; строк 1–3 (одна правка применяется несколько раз — известное наблюдение 12-05); после возврата ключа нет |
| P7 | плоскость документов не собралась (на месте базы — мусорный файл), затем записи в журнал | `journal op=stats`: `documents.without_sink` равен числу записей (при пяти — 5); `sink_error.class = DatabaseError` |
| B | обычный останов прототипа | все процессы, кроме `gui`, `exited` (`gui: terminated` было и раньше); строки `поток уборки документов не остановился` нет; `elapsed_s` не больше 9 |
| T24 | `tools/otel_stand/task24_proof.py` | код выхода 0 |

Любое расхождение — находка: её разбирают до отметки `[DONE]`.
