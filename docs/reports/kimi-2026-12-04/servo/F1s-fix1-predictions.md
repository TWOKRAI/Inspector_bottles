# F1s, круг 2 — предсказания лида до прогона инъекций

Записаны из задания лида дословно, до первого прогона инъекций. После прогонов этот файл не правится.

```
a) restore timeout_s = clamped remaining in call("park") -> red: blind test_accepted_park_with_done_terminal_gives_ok_after_one_park_call, blind test_park_keeps_its_own_timeout_whatever_the_deadline[long_deadline] and [short_deadline], your real-clock test, plus any own test that asserts empty park args.
b) read current_seq() before call -> red: your order test only.
c) compute the wait remainder before call -> red: your "remaining after acceptance" test only.
d) driver passes `lambda: 1` instead of park_current_seq -> red: your real-driver second-park join test only.
e) step 0 back to `deadline <= time.monotonic()` -> red: your NaN case only.
f) remove min(60.0, ...) -> red: your +inf and 1e12 cases only.
```

## Привязка к именам тестов (исполнитель, тоже до прогона)

- «your real-clock test» — `test_real_clock_park_outlives_safe_stop_deadline_and_finishes`
- «your order test» — `test_current_seq_is_read_after_the_park_call_not_before`
- «your remaining after acceptance test» — `test_wait_gets_the_time_remaining_after_park_acceptance`
- «your real-driver second-park join test» — `test_real_driver_safe_stop_joins_the_second_park_not_the_first`
- «your NaN case» — `test_nan_and_minus_inf_deadline_do_not_call_park[nan]`
- «your +inf and 1e12 cases» — `test_huge_deadline_waits_not_longer_than_60_seconds[plus_inf]`, `[1e12]`
- «any own test that asserts empty park args» — таких своих тестов нет: в своём файле аргументы `park` не проверяются.

Все — в `Services/device_hub/tests/test_safe_stop_driver.py`, «blind» — `test_safe_stop_blind_acceptance.py`.
Каждый прогон — оба файла safe_stop без `-k`, всего 39 случаев.
