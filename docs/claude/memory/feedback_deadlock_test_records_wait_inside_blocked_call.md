---
name: deadlock-test-records-wait-inside-blocked-call
description: "Тест «вызов под замком вешает писателя» зелёный и с замком, если событие писателя смотреть ПОСЛЕ возврата вызова — итог wait() записывать внутри самого обратного вызова / lock-held-around-callback hazard test, record the wait result inside the callback, deadlock false green"
module: [services/journal]
mechanism: [concurrency, test-assertions]
role: teamlead
metadata:
  type: feedback
  last-verified: 2026-11-28
---

Тест гонки: хранилище внутри `capabilities()` запускает писателя и ждёт его событие (`wait(3.0)`); после возврата
`journals()` тест проверял `writer_done.is_set()`.

**Замер:** инъекция «вызов хранилища под `_states_lock`» оставляла тест **зелёным**: `wait` истекал, каталог возвращался и
отпускал замок, писатель тут же доходил и ставил событие — проверка после возврата его видела.

**Как применять:** в тесте на «держит замок вокруг обратного вызова» сохранять итог `wait()` внутри самого вызова
(`self.in_time = ev.wait(t)`) и проверять его, а не состояние события потом. Проверка теста — инъекция «вызов под замком»
должна краснеть. См. [[thread-storm-does-not-prove-a-lock]].
