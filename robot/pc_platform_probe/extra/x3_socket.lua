-- =====================================================================
--  Проба x3: TCP-сервер контроллера (S7, S14). Самостоятельный main.lua. Движения НЕТ.
--  API: RL 12.4.8 SocketServer(port, spacing, delimiter, cmd, timeout); пример того же
--  раздела зовёт SocketServer(Port, Spacing, Cmd, Delimiter, Timeout). Пробуются оба.
--  Каждый вызов сокета — под pcall, перед ним пишется STEP. Если вызов завис, STEP
--  показывает, на каком.
--
--  Обмен с ПК (extra_read.py socket): программа выставляет запрос (действие, порт,
--  аргумент, ПОСЛЕДНИМ номер), клиент выполняет и пишет в 0x1606 статус, затем в 0x1605
--  номер. Действия: 1 подключиться, 2 прочитать присланное, 3 послать строку длиной ARG,
--  4 послать AAAA, открыть второго клиента и послать BBBB, 5 закрыть всех,
--  6 переподключиться и послать RECO, 7 подключаться с повторами (выставляется ДО
--  создания сервера). Статус: 1 ок, 2 не вышло, 3 данных нет, 4 второго не приняли.
--  Строка, для которой действие ПК не вышло, помечается «не измерено», а не нулями.
--
--  Блок результата 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=3  0x1601 STATE  0x1602 STEP  0x1603 HEARTBEAT  0x1604 GO
--    0x1605 ack ПК  0x1606 статус ПК  0x1607 базовый порт
--    0x1608 номер запроса, 0x1609 действие, 0x160A порт, 0x160B аргумент
--    0x160C порядок: 0 ни один, 1 синтаксис, 2 пример
--    0x160D, 0x160E попытка синтаксиса / примера: 0 не было, 1 объект, 2 ошибка, 3 nil
--    0x160F базовый порт   0x1610 i32 тики f2
--    0x1612 i32 тики f2 за контрольный DELAY(0.5), 0x1614 i32 его длина по TimerRead
--    0x1616 Send("ping"): 1 вернулся, 2 ошибка; 0x1617 i32 мс; 0x1619 статус ПК подключения
--    0x1620 + 17*i  Receive на пустом входе, i=0..3 (таймауты 0.5, 0.001, 0.05, 2.0 с):
--      сервер (1/2/3), таймаут мс, три вызова по: i32 мс, i32 тики f2, вид ответа
--    0x1668 + 7*j  длинные строки 64/256/1024/4096: послано, вид первого ответа, его
--      длина, длина всего, число вызовов Receive, i32 мс
--    0x1688 + 3*k  два клиента, чтения k=0..2: вид, первый байт, длина
--    0x1691 Send двум  0x1692 CheckStatus  0x1693 его код ошибки
--    0x1694 CheckAllStatus (1/2)  0x1695 сколько портов вернул  0x1696 статус ПК
--    0x1698 разрыв: статус до; 0x1699 вид Receive; 0x169A i32 мс; 0x169C Send;
--      0x169D i32 мс; 0x169F статус после; 0x16A0 вид после переподключения;
--      0x16A1 длина; 0x16A2 статус ПК переподключения
--    0x16A8 Receive без клиента: сервер, вид, i32 мс, i32 тики f2
--    0x16C0..0x16DF хвост текста последней ошибки  0x16E0 STEP этой ошибки
--    0x16E1 причина STATE=5: 1 ПК не ответил на запрос, 2 ошибка самой программы
--    0x16AE первый байт после переподключения  0x16B0 статус ПК чтения после ping
--    0x16B1..0x16BF хвост текста ПЕРВОЙ ошибки создания сервера
--    0x16A3..0x16A5 ответ Receive на пустом входе: вид, длина, первый байт
--  «Данных нет»: nil, ошибка, ответ нулевой длины или тот же ответ, что на пустом входе.
--    0x16E2 + 4*j  строка j: статус ПК, конец (1 вся, 2 платформа перестала отдавать,
--      3 предел вызовов пробы, 4 чужие байты, 5 остаток в буфере, 6 ПК не смог),
--      выброшено байт при очистке, буфер после очистки пуст (1)
--    0x16F2 + i статус ПК подключения замера i   0x16F6 порт главного сервера (0 нет)
--    0x16F7..0x16FC коды создания: по портам (базовый, +1, +5) пара синтаксис/пример
--    0x16FD статус ПК первого клиента  0x16FE буфер перед двумя клиентами пуст (1)
--    0x16FF статус ПК чтения после Send двум
--  Вид ответа Receive: 1 непустая строка, 2 таблица, 3 nil, 4 пустая строка, 5 ошибка,
--    6 другое, 7 не измерено. CheckStatus: 1 Connected, 2 DisConnected, 3 другое,
--    5 ошибка, 7 не измерено. Вызов: 1 ок, 2 ошибка, 3 вернул nil, 4 не измерено.
--  STEP: 10..15 создание главного сервера (пары синтаксис/пример на три порта),
--    20 Send, 31..33 серверы таймаутов, 100 + 10*i + k Receive на пустом входе,
--    41..44 строки, 40 и 46..49 очистка буфера, 50..56 два клиента, 57 очистка,
--    60..64 разрыв, 70 сервер без клиента, 71 Receive без клиента.
-- =====================================================================

local PROBE = 3
local BASE, ID, STATE, STEP, HB, GO = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604
local ACK, PCSTAT, IN_PORT = 0x1605, 0x1606, 0x1607
local ERRTEXT, ERRSTEP, FAIL = 0x16C0, 0x16E0, 0x16E1
local PORT_DEFAULT = 5300
local SPACING, DELIM = ";", "*"                -- DELIM виден клиенту на проводе после Send
local ACK_TRIES = 3000                         -- × DELAY(0.01): ждём ПК не меньше 30 с
local DRAIN_MAX = 600                          -- предел вызовов Receive при очистке буфера
local DRAIN_MS = 10000                         -- и предел суммарного времени этих вызовов
local NOT_MEASURED, CALL_SKIPPED = 7, 4        -- «не измерено» в видах/статусах и в вызовах

X3_ticks = 0
local hb, req_seq, cur_step = 0, 0, 0

local function s16(v)
  v = math.floor((v or 0) + 0.5) % 65536
  if v >= 32768 then return v - 65536 end
  return v
end
local function rd(addr)
  local ok, v = pcall(ReadModbus, addr, "W")
  if not ok or v == nil then return nil end
  return math.floor(v) % 65536
end
local function wr(addr, v) pcall(WriteModbus, addr, "W", s16(v)) end
local function wi32(addr, v)
  v = math.floor(v) % 4294967296
  wr(addr, v % 65536)
  wr(addr + 1, math.floor(v / 65536))
end
local function step(n)
  cur_step = n
  wr(STEP, n)
end
local function fail_text(err)
  local s = tostring(err)
  print("x3 STEP " .. cur_step .. " ошибка: " .. s)
  if #s > 64 then s = string.sub(s, #s - 63) end
  for i = 0, 31 do
    wr(ERRTEXT + i, (string.byte(s, 2 * i + 1) or 0) * 256 + (string.byte(s, 2 * i + 2) or 0))
  end
  wr(ERRSTEP, cur_step)
end
local function beat()
  hb = (hb + 1) % 32768
  wr(HB, hb)
end

-- наличие проверяется сравнением с nil: каким type() отвечают встроенные функции, не доказано
local has_timer = TimerOn ~= nil and TimerRead ~= nil
local function timer_start() if has_timer then pcall(TimerOn) end end
local function timer_ms()
  if not has_timer then return -1 end
  local ok, v = pcall(TimerRead)
  if ok and type(v) == "number" then return v end
  return -1
end

-- Выставить запрос ПК, не дожидаясь ответа.
local function post(action, port, arg)
  req_seq = req_seq + 1
  wr(0x1609, action)
  wr(0x160A, port or 0)
  wr(0x160B, arg or 0)
  wr(0x1608, req_seq)                          -- номер пишется последним
end

-- Дождаться ответа. Возврат: статус ПК (1 ок, 2 не вышло, 3 данных нет, 4 второго клиента
-- не приняли) или nil — ПК молчит.
local function await()
  for _ = 1, ACK_TRIES do
    if rd(ACK) == req_seq then
      local status = rd(PCSTAT) or 2
      DELAY(0.2)                               -- серверу принять подключение и данные
      return status
    end
    beat()
    DELAY(0.01)
  end
  print("x3: ПК не ответил на запрос " .. req_seq .. " — стоп")
  return nil
end

local function ask(action, port, arg)
  post(action, port, arg)
  return await()
end

local create_failed = false
-- Первая ошибка создания — отдельно: её не должны затереть следующие попытки.
local function first_create_error(err)
  if create_failed then return end
  create_failed = true
  local s = tostring(err)
  if #s > 30 then s = string.sub(s, #s - 29) end
  for i = 0, 14 do
    wr(0x16B1 + i, (string.byte(s, 2 * i + 1) or 0) * 256 + (string.byte(s, 2 * i + 2) or 0))
  end
end

-- Создать сервер в порядке аргументов order (1 синтаксис, 2 пример). Возврат: объект, код.
local function create(order, port, timeout, at_step)
  step(at_step)
  local ok, obj
  if order == 1 then
    ok, obj = pcall(SocketServer, port, SPACING, DELIM, nil, timeout)
  else
    ok, obj = pcall(SocketServer, port, SPACING, nil, DELIM, timeout)
  end
  if not ok then
    first_create_error(obj)
    fail_text(obj)
    return nil, 2
  end
  if not obj then return nil, 3 end
  return obj, 1
end

-- Receive с замером. Возврат: вид, длина, первый байт, мс, тики f2 за время вызова.
local function receive(obj, at_step, quiet)
  step(at_step)
  local ticks = X3_ticks
  timer_start()
  local ok, ret = pcall(function() return obj:Receive() end)
  local ms = timer_ms()
  ticks = X3_ticks - ticks
  local kind, len, first = 6, 0, 0
  if not ok then
    kind = 5
    fail_text(ret)
  elseif ret == nil then
    kind = 3
  elseif type(ret) == "string" then
    kind = (#ret > 0) and 1 or 4
    len, first = #ret, string.byte(ret, 1) or 0
  elseif type(ret) == "table" then
    kind = 2
    for i = 1, #ret do len = len + #tostring(ret[i]) end
    if #ret > 1 then len = len + #ret - 1 end
    if #ret > 0 then first = string.byte(tostring(ret[1]), 1) or 0 end
  end
  if not quiet then print("x3 STEP " .. at_step .. " Receive: вид " .. kind .. " длина " .. len .. " мс " .. ms .. " тики f2 " .. ticks) end
  return kind, len, first, ms, ticks
end

-- Ответы, виденные на пустом входе (STEP 100..102): платформа может отвечать по таймауту
-- не nil, а строкой или таблицей. Такой же ответ позже — тоже «данных нет».
local idle_replies = {}
local function reply_key(kind, len, first) return kind .. ":" .. len .. ":" .. first end
local function no_data(kind, len, first)
  if kind ~= 1 and kind ~= 2 then return true end
  if len == 0 then return true end             -- пустой ответ любой формы
  return idle_replies[reply_key(kind, len, first)] == true
end

local function send(obj, text, at_step)
  step(at_step)
  timer_start()
  local ok, err = pcall(function() obj:Send(text) end)
  local ms = timer_ms()
  if not ok then fail_text(err) end
  print("x3 STEP " .. at_step .. " Send: " .. (ok and "вернулся" or "ошибка") .. " мс " .. ms)
  return ok and 1 or 2, ms
end

local function check_status(obj, at_step)
  step(at_step)
  local ok, port, status, code = pcall(function() return obj:CheckStatus() end)
  local result = 3
  if not ok then
    result = 5
    fail_text(port)
  elseif status == "Connected" then
    result = 1
  elseif status == "DisConnected" then
    result = 2
  end
  print("x3 STEP " .. at_step .. " CheckStatus: " .. tostring(port) .. " " .. tostring(status) .. " " .. tostring(code))
  return result, (type(code) == "number") and code or -1
end

-- Выбрать всё, что осталось во входном буфере. Возврат: сколько байт выброшено и
-- true — платформа ответила «данных нет»; false — упёрлись в предел вызовов, буфер грязный.
local function drain(obj, at_step)
  local bytes, spent = 0, 0
  for _ = 1, DRAIN_MAX do
    local kind, len, first, ms = receive(obj, at_step, true)
    if no_data(kind, len, first) then return bytes, true end
    bytes = bytes + len
    beat()
    if ms > 0 then spent = spent + ms end
    if spent >= DRAIN_MS then break end
  end
  print("x3 STEP " .. at_step .. ": буфер не опустел (предел вызовов или времени)")
  return bytes, false
end

-- Замер i; pc — статус подключения клиента: без клиента не меряем.
local function empty_receives(i, obj, pc)
  wr(0x16F2 + i, pc)
  for k = 0, 2 do
    local at = 0x1620 + 17 * i + 2 + 5 * k
    local kind, ms, ticks = NOT_MEASURED, -1, -1
    if pc == 1 then
      local got = {receive(obj, 100 + 10 * i + k)}
      kind, ms, ticks = got[1], got[4], got[5]
      if i == 0 then
        idle_replies[reply_key(got[1], got[2], got[3])] = true
        wr(0x16A3, got[1])
        wr(0x16A4, got[2])
        wr(0x16A5, got[3])
      end
      beat()
      DELAY(0.05)
    end
    wi32(at, ms)
    wi32(at + 2, ticks)
    wr(at + 4, kind)
  end
end

-- Длинные строки. У каждой длины свой байт (C, D, E, F): чужие данные видны.
-- Конец замера: 1 принята вся, 2 платформа перестала отдавать, 3 предел вызовов пробы,
-- 4 чужие байты, 5 не измерено (в буфере остаток), 6 не измерено (ПК не смог).
local function long_lines(obj, port, connected)
  local lengths = {64, 256, 1024, 4096}
  local clean = true
  if connected then
    local _
    _, clean = drain(obj, 40)
  end
  for j = 1, #lengths do
    local want, at, extra = lengths[j], 0x1668 + 7 * (j - 1), 0x16E2 + 4 * (j - 1)
    local pc, finish, first_kind, first_len = 0, 6, NOT_MEASURED, 0
    local total, calls, spent, drained = 0, 0, -1, 0
    if connected and not clean then
      finish = 5
    elseif connected then
      pc = ask(3, port, want)
      if not pc then return false end
      if pc == 1 then
        local cap = math.floor(want / 16) + 8
        finish, spent = 3, 0
        while calls < cap do                   -- строка может прийти частями
          local kind, len, first, ms = receive(obj, 40 + j, true)
          calls = calls + 1
          if calls == 1 then first_kind, first_len = kind, len end
          if ms < 0 or spent < 0 then spent = -1 else spent = spent + ms end
          if no_data(kind, len, first) then finish = 2; break end
          if first ~= 66 + j then finish = 4; break end
          total = total + len
          if total >= want then finish = 1; break end
          beat()
        end
      end
      drained, clean = drain(obj, 45 + j)
    end
    wr(at, want)
    wr(at + 1, first_kind)
    wr(at + 2, first_len)
    wr(at + 3, total)
    wr(at + 4, calls)
    wi32(at + 5, spent)
    wr(extra, pc)
    wr(extra + 1, finish)
    wr(extra + 2, drained)
    wr(extra + 3, clean and 1 or 0)
    print("x3 строка " .. want .. ": принято " .. total .. " вызовов " .. calls .. " конец " .. finish)
  end
  return true
end

-- Возврат: false — ПК молчит; второе значение — есть ли живой первый клиент.
local function two_clients(obj, port)
  step(50)
  local first = ask(1, port)
  if not first then return false end
  wr(0x16FD, first)
  local live, clean, second = first == 1, false, 0
  if live then
    local _
    _, clean = drain(obj, 50)
  end
  wr(0x16FE, clean and 1 or 0)
  if clean then
    second = ask(4, port)
    if not second then return false end
  end
  wr(0x1696, second)
  for k = 0, 2 do
    local kind, len, byte = NOT_MEASURED, 0, 0
    if clean and second ~= 2 then kind, len, byte = receive(obj, 51 + k) end
    wr(0x1688 + 3 * k, kind)
    wr(0x1689 + 3 * k, byte)
    wr(0x168A + 3 * k, len)
  end
  if not live then
    wr(0x1691, CALL_SKIPPED)
    wr(0x1692, NOT_MEASURED)
    wr(0x1694, CALL_SKIPPED)
    return true, false
  end
  local status, code = check_status(obj, 54)
  wr(0x1692, status)
  wr(0x1693, code)
  step(55)
  if CheckAllStatus ~= nil then
    local ok, ports = pcall(CheckAllStatus)
    wr(0x1694, ok and 1 or 2)
    if not ok then fail_text(ports) end
    wr(0x1695, (ok and type(ports) == "table") and #ports or -1)
  else
    wr(0x1694, 2)
    wr(0x1695, -1)
  end
  wr(0x1691, (send(obj, "two", 56)))
  local read = ask(2, port)
  if not read then return false end
  wr(0x16FF, read)
  return true, true
end

local function disconnect(obj, port, live)
  if not live then                             -- не было клиента — не было и разрыва
    wr(0x1698, NOT_MEASURED)
    wr(0x1699, NOT_MEASURED)
    wi32(0x169A, -1)
    wr(0x169C, CALL_SKIPPED)
    wi32(0x169D, -1)
    wr(0x169F, NOT_MEASURED)
    wr(0x16A0, NOT_MEASURED)
    return true
  end
  drain(obj, 57)
  if not ask(5, port) then return false end
  wr(0x1698, (check_status(obj, 60)))
  local kind, _, _, ms = receive(obj, 61)
  wr(0x1699, kind)
  wi32(0x169A, ms)
  local sent, send_ms = send(obj, "gone", 62)
  wr(0x169C, sent)
  wi32(0x169D, send_ms)
  wr(0x169F, (check_status(obj, 63)))
  local pc = ask(6, port)
  if not pc then return false end
  wr(0x16A2, pc)
  local kind2, len2, byte2 = NOT_MEASURED, 0, 0
  if pc == 1 then kind2, len2, byte2 = receive(obj, 64) end
  wr(0x16A0, kind2)
  wr(0x16A1, len2)
  wr(0x16AE, byte2)
  return true
end

-- Вся проба. false — ПК перестал отвечать.
local function run()
  local base = rd(IN_PORT) or 0
  if base < 3000 or base > 9990 then base = PORT_DEFAULT end
  wr(0x160F, base)

  local ticks = X3_ticks                       -- контроль: тикает ли f2, пока f1 в DELAY
  timer_start()
  DELAY(0.5)
  wi32(0x1612, X3_ticks - ticks)
  wi32(0x1614, timer_ms())

  -- Оба порядка аргументов на одном порту; не вышли оба — следующий порт (мог быть занят).
  -- Клиента ПК просим ДО создания: SocketServer может не вернуться, пока никто не подключён.
  local candidates = {base, base + 1, base + 5}
  local order, main_port, obj = 0, 0, nil
  for p = 1, #candidates do
    local port = candidates[p]
    wr(0x160D, 0)
    wr(0x160E, 0)
    post(7, port)
    -- порты чередуют, с какого порядка начать: если неудачный вызов оставляет порт
    -- занятым, второй порядок получит свой чистый порт первым
    for turn = 1, 2 do
      local o = (p % 2 == 1) and turn or (3 - turn)
      local server, code = create(o, port, 0.5, 8 + 2 * p + o - 1)
      wr(0x160D + o - 1, code)
      wr(0x16F7 + 2 * (p - 1) + o - 1, code)
      if server then
        obj, order, main_port = server, o, port
        break
      end
    end
    if obj then break end
  end
  wr(0x160C, order)
  wr(0x16F6, main_port)
  if not obj then
    print("x3: SocketServer не создан ни в одном порядке аргументов ни на одном порту")
    return true
  end
  print("x3: сервер на порту " .. main_port .. ", порядок " .. order)

  local pc = await()
  if not pc then return false end
  local connected = pc == 1
  wr(0x1619, pc)
  local sent, send_ms = CALL_SKIPPED, -1
  if connected then sent, send_ms = send(obj, "ping", 20) end
  wr(0x1616, sent)
  wi32(0x1617, send_ms)
  if connected then
    local read = ask(2, main_port)
    if not read then return false end
    wr(0x16B0, read)
  end

  wr(0x1620, 1)
  wr(0x1621, 500)
  empty_receives(0, obj, pc)

  if not long_lines(obj, main_port, connected) then return false end
  local ok, live = two_clients(obj, main_port)
  if not ok then return false end
  if not disconnect(obj, main_port, live) then return false end
  if not ask(5, main_port) then return false end

  local timeouts = {0.001, 0.05, 2.0}
  for i = 1, #timeouts do
    local port, row = base + 1 + i, 0x1620 + 17 * i
    wr(row + 1, timeouts[i] * 1000)
    post(7, port)
    local server, created = create(order, port, timeouts[i], 30 + i)
    wr(row, created)
    if server then
      local joined = await()
      if not joined then return false end
      empty_receives(i, server, joined)
      if not ask(5, port) then return false end
    end
  end

  -- последним и без клиента: и создание, и Receive здесь могут не вернуться
  if not ask(5, 0) then return false end
  local lonely, created = create(order, base + 8, 0.5, 70)
  wr(0x16A8, created)
  if lonely then
    local kind, _, _, ms, waited = receive(lonely, 71)
    wr(0x16A9, kind)
    wi32(0x16AA, ms)
    wi32(0x16AC, waited)
  end
  return true
end

function f1()
  wr(STATE, 1)
  print("x3: жду GO (движения нет)")
  while rd(GO) ~= 1 do
    beat()
    DELAY(0.05)
  end
  wr(STATE, 2)
  if SocketServer == nil then
    wr(STATE, 4)
    print("x3: нет SocketServer")
  else
    local ok, finished = pcall(run)
    if ok and finished then
      wr(STATE, 3)
      print("x3: готово")
    else
      if not ok then fail_text(finished) end
      wr(FAIL, ok and 1 or 2)
      wr(STATE, 5)
    end
  end
  while true do
    beat()
    DELAY(0.05)
  end
end

-- f2: только счётчик тиков (без while и DELAY): тикает ли кто-то, пока f1 ждёт в Receive.
function f2()
  X3_ticks = X3_ticks + 1
  wi32(0x1610, X3_ticks)
end

-- ── старт ──
for a = BASE, BASE + 0xFF do wr(a, 0) end
wr(ID, PROBE)
if MultiTask == nil then
  wr(STATE, 4)
  print("x3: нет MultiTask — проба невозможна")
else
  wr(STEP, 1)
  MultiTask(f1, f2)
end
