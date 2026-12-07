# Проба x4 (с движением, VRC)

Состояние: готово, STEP 99.
Возврат: возврат не нужен: рука в старте.
Простой, за 1848 мс: f2 — 41742 тиков, f3 — 41742.
S2, за 523 мс MovL: f2 — 19 тиков, f3 — 19.
S3: входов 56, выходов 56, обрывов не замечено; конец хода пришёлся на вызов f2 5 раз, f1 получила управление посреди вызова 0 раз.
S6, f2 читает 0 слов: до возврата MovL 4293 мс, до успокоения 4893 мс (медианы трёх).
S6, f2 читает 30 слов: до возврата MovL 4278 мс, до успокоения 4896 мс (медианы трёх).
S6, f2 читает 60 слов: до возврата MovL 4318 мс, до успокоения 4960 мс (медианы трёх).

| поле | значение |
|---|---|
| probe_id | 4 |
| step | 99 |
| state | готово |
| reason | отказа не было |
| stop | стопа не было |
| return | возврат не нужен: рука в старте |
| start_pose | [437.0, -266.9, 0.0, -62.8] |
| idle_task2 | 41742 |
| idle_task3 | 41742 |
| idle_ms | 1848 |
| s2_move_code | замерено |
| s2_move_f2_mid | 13 |
| s2_move_f2 | 19 |
| s2_move_f3 | 19 |
| s2_move_ms | 523 |
| s3_code | все ходы |
| s3_moves | 20 |
| s3_enter | 56 |
| s3_exit | 56 |
| s3_cut | 0 |
| s3_f1_saw_inside | 0 |
| s3_max_ms | 157 |
| s3_ended_inside | 5 |
| s6_0_code | замерено |
| s6_0_words | 0 |
| s6_0_ms_return | 4267 |
| s6_0_ms_settled | 4956 |
| s6_0_f2_ticks | 744 |
| s6_0_reads | 0 |
| s6_1_code | замерено |
| s6_1_words | 30 |
| s6_1_ms_return | 4278 |
| s6_1_ms_settled | 4896 |
| s6_1_f2_ticks | 632 |
| s6_1_reads | 632 |
| s6_2_code | замерено |
| s6_2_words | 60 |
| s6_2_ms_return | 4318 |
| s6_2_ms_settled | 4960 |
| s6_2_f2_ticks | 675 |
| s6_2_reads | 675 |
| s6_3_code | замерено |
| s6_3_words | 0 |
| s6_3_ms_return | 4295 |
| s6_3_ms_settled | 4893 |
| s6_3_f2_ticks | 821 |
| s6_3_reads | 0 |
| s6_4_code | замерено |
| s6_4_words | 30 |
| s6_4_ms_return | 4257 |
| s6_4_ms_settled | 4827 |
| s6_4_f2_ticks | 693 |
| s6_4_reads | 693 |
| s6_5_code | замерено |
| s6_5_words | 60 |
| s6_5_ms_return | 4288 |
| s6_5_ms_settled | 4935 |
| s6_5_f2_ticks | 638 |
| s6_5_reads | 638 |
| s6_6_code | замерено |
| s6_6_words | 0 |
| s6_6_ms_return | 4293 |
| s6_6_ms_settled | 4855 |
| s6_6_f2_ticks | 929 |
| s6_6_reads | 0 |
| s6_7_code | замерено |
| s6_7_words | 30 |
| s6_7_ms_return | 4446 |
| s6_7_ms_settled | 4914 |
| s6_7_f2_ticks | 545 |
| s6_7_reads | 545 |
| s6_8_code | замерено |
| s6_8_words | 60 |
| s6_8_ms_return | 4344 |
| s6_8_ms_settled | 4983 |
| s6_8_f2_ticks | 548 |
| s6_8_reads | 548 |
