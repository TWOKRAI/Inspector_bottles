-- =====================================================================
--  Проба x8 «баланс». Самостоятельный main.lua. ЕСТЬ ДВИЖЕНИЕ. Только Virtual Robot.
--  Без GO ничего не двигается. Клиент и сервер для f3 — extra/x8_read.py.
--  СЕРВО: после GO и проверок позы проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--
--  Три задачи MultiTask:
--    f1 — только движение, по командам ПК. Цели зашиты здесь, ПК координат не передаёт.
--    f2 — регистры Modbus: STOP, «стоп замера», запрос позы, отдача позы каждый N-й такт.
--    f3 — ConnectMBC на 127.0.0.1:5031. ConnectMBC и CloseMBC зовутся только пока рука стоит.
--         Успех чтения — только ret > 0. Любой отказ чтения: соединение больше не используется,
--         в простое CloseMBC и новый ConnectMBC. MBC выключили — сразу CloseMBC, поэтому
--         открытое соединение не простаивает (мануал: после простоя > 4 с оно может зависнуть).
--
--  TimerRead на VRC стоит около 16 мс, поэтому ни в одном такте f1/f2/f3 и ни в одном замеряемом
--  цикле его нет: только по одному разу до и после серии. Период отдачи считается тактами f2,
--  частоты 5/10/20 Гц задаёт ПК своими запросами по своим часам.
--
--  Что движется (только X от позы на старте программы, Y/Z/RZ как прочитаны на старте):
--    цепочка PASS: 20 точек по 2 мм, до +20 мм и обратно, 10 %;
--    один MovL на +40 мм (его прерывает «стоп замера») и MovL назад, 10 %.
--  Проверка на старте, по фактической позе, до любого движения (повторяется на GO):
--    X >= 0 и (|X|+50)^2 + (|Y|+50)^2 <= 590^2 (мм). Запас 50 мм покрывает все цели (0..45 мм по +X).
--  Не прошла — отказ 16 или 2. Поза не читается — 1, RobotHand не 0 и не 1 — 15.
--  STOP: регистр 0x1607, любое ненулевое. Защёлкивается, после него команд хода нет.
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=8  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP  0x1603 HEARTBEAT  0x1604 GO  0x1607 STOP
--    0x1608 REASON (1 поза, 2 досягаемость, 3 точки, 4 нет функции, 5 скорость, 6 рука не там,
--           8 STOP до GO, 12 ошибка f2, 14 серво, 15 RobotHand не 0/1, 16 стартовый X < 0)
--    0x1609 STOPPED  0x160A RETURN  0x160B STEP ошибки  0x160C..0x160F поза на старте ×0.1
--    0x1610 поза записана
--  Пишет ПК:
--    0x1620 отдача позы: 0 — только по запросу, N — каждый N-й такт f2
--    0x1621 счётчик запроса позы   0x1622 MBC вкл (1)   0x1623 счётчик «стопа замера»
--    0x1624 команда (1 цепочка, 2 ход +40 со стопом, 3 цены в простое, 4 проверка MBC, 9 конец)
--    0x1625 номер команды (писать последним)
--  Пишет робот:
--    0x1630 эхо запроса  0x1631..0x1634 поза X,Y,Z,RZ ×0.1  0x1635 номер отдачи
--    0x1636 эхо «стопа замера»  0x1638 номер выполненной команды  0x1639 её код (1 ок,
--    2 ошибка, 3 STOP, 4 поза не успокоилась, 5 рука не в старте,
--    6 MotionStop не остановил, 7 ход +40 не сдвинул руку; любой код кроме 1 кончает прогон)
--    0x163A замеряемый ход: 1 — MovL ещё идёт, 2 — вернулся, ждём покоя, 0 — покой
--    цепочка 0x1640: i32 мс до возврата последнего MovL, отдач по тактам, ответов на запрос,
--            i32 удачных чтений MBC, отказов MBC, тактов f2, тактов f3
--    стоп    0x1650: увиден(1), X при виде ×0.1, X покоя ×0.1 (оба от старта),
--            мс подтверждения покоя (ПК вычитает их из своего времени), мс шага цикла ожидания
--    цены    0x1660: раз и i32 мс (4 геттера), раз и i32 мс (5 WriteModbus),
--            раз и i32 мс (TimerRead)
--    MBC     0x1670: состояние (1 ок, 2 нет соединения, 3 чтение не вышло, 4 нет функций,
--            5 выключен и закрыт), токен сервера, подключений, закрытий, отказов чтения,
--            сколько чтений прошло в серии
--    0x16C0..0x16C4 черновик замера записи   0x16E0..0x16FF текст ошибки
-- =====================================================================

local PROBE = 8
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local C_PERIOD, C_MBC, C_KIND, C_SEQ = 0x1620, 0x1622, 0x1624, 0x1625
local ANS, POSE, PUBSEQ, HALTACK, DONE, CODE, MOVING = 0x1630, 0x1631, 0x1635, 0x1636, 0x1638, 0x1639, 0x163A
local R_CHAIN, R_HALT, R_COST, R_MBC, SCRATCH, ERRTEXT = 0x1640, 0x1650, 0x1660, 0x1670, 0x16C0, 0x16E0

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local HOME_ID, HOME, FAR_ID, FAR = 81, "GL_PROBE", 82, "GL_PROBE_FAR"
local POOL_BASE = 100
-- все смещения целей по +X, мм. Только литералы, каждое в 0..45.
local CHAIN = {2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 18, 16, 14, 12, 10, 8, 6, 4, 2, 0}
local FAR_OFF, MAX_OFF = 40, 45
local SPD, MAX_SPD = 10, 30                         -- %
local GET_N, WR_N, TR_N = 30, 2000, 50              -- повторы замеров цен в простое
local MBC_HOST, MBC_PORT, MBC_G = "127.0.0.1", 5031, 1
local MBC_ADDR, MBC_SERIES_ADDR, MBC_SERIES_N = 0x1000, 0x1001, 200
local MBC_TIMEOUT, MBC_MAX_FAILS = 200, 3

-- общее состояние задач — глобалы, как в x4
M8_hb, M8_c2, M8_c3 = 0, 0, 0
M8_stopped, M8_running, M8_moving = false, false, false
M8_task_err = nil
M8_req_last, M8_halt_last = 0, 0
M8_pub, M8_ans, M8_pubseq, M8_since = 0, 0, 0, 0
M8_haltable, M8_halt_hit, M8_halt_x = false, false, nil
M8_lost = false                                   -- возврат в старт не доехал
M8_mbc_on, M8_mbc_was_on, M8_conn, M8_broken, M8_gave_up = false, false, false, false, false
M8_mbc_state, M8_fails, M8_series = 0, 0, false
M8_mbc_ok, M8_mbc_bad, M8_connects, M8_closes = 0, 0, 0, 0

local boot = nil

local function s16(v)
  v = math.floor((v or 0) + 0.5) % 65536
  if v >= 32768 then return v - 65536 end
  return v
end
local function abs(v) if v < 0 then return -v end; return v end
local function rd(addr)
  local ok, v = pcall(ReadModbus, addr, "W")
  if not ok or v == nil then return nil end
  return math.floor(v) % 65536
end
local function wr(addr, v) pcall(WriteModbus, addr, "W", s16(v)) end
local function wi32(addr, v)
  v = math.floor(v + 0.5) % 4294967296
  wr(addr, v % 65536)
  wr(addr + 1, math.floor(v / 65536))
end
local function wtext(s)
  s = tostring(s)
  for i = 0, 31 do
    wr(ERRTEXT + i, (string.byte(s, 2 * i + 1) or 0) * 256 + (string.byte(s, 2 * i + 2) or 0))
  end
end
-- ДОРОГОЙ вызов (около 16 мс на VRC): только вокруг серии, никогда внутри цикла или такта
local function ms()
  local ok, v = pcall(TimerRead)
  if ok and type(v) == "number" then return v end
  return 0
end

-- число от геттера или nil
local function get(f)
  local ok, v = pcall(f)
  if ok and type(v) == "number" then return v end
  return nil
end

-- оси в мм и градусах ровно как отданы платформой; nil, если хоть одна не читается
local function axes()
  local x, y, z, r = get(RobotX), get(RobotY), get(RobotZ), get(RobotRZ)
  if not (x and y and z and r) then return nil end
  return {x = x, y = y, z = z, r = r}
end

local function pose()
  local p = axes()
  if p then p.hand = get(RobotHand) end
  return p
end

local function same_place(a, b, tol)
  return abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol and abs(a.z - b.z) <= tol and abs(a.r - b.r) <= tol
end

-- =====================  ЦЕЛИ  ======================================
-- Проверка стартовой позы (решение лида 2026-12-07, как в x4): запас 50 мм покрывает все цели,
-- а при X >= 0 ход по +X только увеличивает радиус и не заходит во внутреннюю мёртвую зону.
local function start_reason(p)
  if p.hand ~= 0 and p.hand ~= 1 then return 15 end
  if p.x < 0 then return 16 end
  local a, b = abs(p.x) + 50, abs(p.y) + 50
  if a * a + b * b > 590 * 590 then return 2 end
  return nil
end

local function offsets_ok()
  if FAR_OFF < 0 or FAR_OFF > MAX_OFF then return false end
  for i = 1, #CHAIN do
    if CHAIN[i] < 0 or CHAIN[i] > MAX_OFF then return false end
  end
  return true
end

local function verify_point(pt, x)
  local want = {X = x, Y = boot.y, Z = boot.z, RZ = boot.r}
  local keys = {"X", "Y", "Z", "RZ"}
  for i = 1, #keys do
    local ok, v = pcall(ReadPoint, pt, keys[i])
    if not ok or type(v) ~= "number" then return "ReadPoint(" .. keys[i] .. ") не читается" end
    if abs(v - want[keys[i]]) > 0.05 then
      return "точка " .. tostring(pt) .. " " .. keys[i] .. "=" .. tostring(v) .. ", ожидалось " .. tostring(want[keys[i]])
    end
  end
  return nil
end

-- точка объявляется в позе старта, меняется только X
local function declare(id, name, key, off)
  SetGlobalPoint(id, name, boot.x, boot.y, boot.z, boot.r, boot.hand, 0, 0, POSTURE)
  if off ~= 0 then WritePoint(key, "X", boot.x + off) end
  local bad = verify_point(key, boot.x + off)
  if bad then error(bad, 0) end
end

-- =====================  СТОП, ОЖИДАНИЕ, ХОД  =======================
-- STOP защёлкивается. Не прочитался регистр — тоже стоп: иначе его нельзя было бы выполнить.
local function stop_seen()
  if M8_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M8_stopped = true
    wr(R_STOPPED, 1)
  end
  return M8_stopped
end

local function beat()
  M8_hb = (M8_hb + 1) % 32768
  wr(HB, M8_hb)
end

local function tick()                             -- один такт ожидания в f1
  beat()
  DELAY(0.01)
end

-- MovL возвращается раньше, чем рука доехала. Ждём 10 чтений подряд в пределах 0.05 мм.
-- STOP выполняется и здесь. timed: TimerRead один раз до серии и один после; возвращаются мс
-- на подтверждение покоя после первого неподвижного чтения и средний шаг цикла.
local function settle(timed)
  local ref, same, first, n, c = nil, 0, 0, 0, nil
  local t0 = timed and ms() or 0
  for i = 1, 120 do
    n = i
    if stop_seen() then pcall(MotionStop) end
    beat()
    DELAY(0.025)
    c = axes()
    if c and ref and same_place(c, ref, 0.05) then
      same = same + 1
    else
      ref, same, first = c, c and 1 or 0, i
    end
    if same >= 10 then break end
  end
  local confirm, step = 0, 0
  if timed then
    local total = ms() - t0
    confirm, step = total * (n - first) / n, total / n
  end
  return c, same >= 10, confirm, step
end

local function set_speed(spd)
  if spd > MAX_SPD then return false end
  return (pcall(Override, spd))
end

local function refuse(reason, text)
  wr(R_REASON, reason)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x8: ОТКАЗ " .. reason .. " " .. tostring(text or ""))
end

-- серво включаем сами. Геттера состояния нет: «успех» — только то, что вызов не бросил.
local function servo_on()
  local ok, err = pcall(function() RobotServoOn() end)
  if not ok then refuse(14, err) end
  return ok
end

-- =====================  f2: РЕГИСТРЫ  ==============================
-- 4 геттера, 4 записи позы и номер отдачи. Зовётся только по запросу или по периоду.
local function publish()
  local p = axes()
  if not p then return false end
  wr(POSE, p.x * 10); wr(POSE + 1, p.y * 10); wr(POSE + 2, p.z * 10); wr(POSE + 3, p.r * 10)
  M8_pubseq = (M8_pubseq + 1) % 32768
  wr(PUBSEQ, M8_pubseq)
  return true
end

-- «стоп замера»: только ход +40. Не защёлкивается и не заменяет STOP.
local function halt_now(number)
  if M8_haltable and not M8_halt_hit then
    M8_halt_hit = true
    pcall(MotionStop)                             -- сначала стоп, потом чтение позы
    M8_halt_x = get(RobotX)
  end
  wr(HALTACK, number)
end

local function com_step()
  M8_c2 = M8_c2 + 1
  if stop_seen() and M8_moving then pcall(MotionStop) end
  local c = MultiReadModbus(C_PERIOD, 4, "W")     -- период, запрос, MBC, стоп замера
  local period, req = c[1] % 65536, c[2] % 65536
  M8_mbc_on = c[3] % 65536 == 1
  local halt = c[4] % 65536
  if halt ~= M8_halt_last then
    M8_halt_last = halt
    if halt ~= 0 then halt_now(halt) end
  end
  if req ~= M8_req_last then
    M8_req_last = req
    if req ~= 0 and publish() then
      M8_ans = M8_ans + 1
      wr(ANS, req)                                -- эхо ПОСЛЕ позы
    end
  elseif period > 0 then                          -- каждый N-й такт f2, без таймера
    M8_since = M8_since + 1
    if M8_since >= period then
      M8_since = 0
      if publish() then M8_pub = M8_pub + 1 end
    end
  end
end

function f2()
  local ok, err = pcall(com_step)
  if not ok then
    M8_task_err = tostring(err)
    M8_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

-- =====================  f3: ConnectMBC  ============================
-- f3 не командует движением и не трогает регистры команд.
local function mbc_state(value)
  if M8_mbc_state == value then return end
  M8_mbc_state = value
  if not M8_moving then wr(R_MBC, value) end      -- в ходе лишних записей не делаем
end

local function mbc_close()
  pcall(CloseMBC, MBC_G)
  M8_conn, M8_broken = false, false
  M8_closes = M8_closes + 1
  wr(R_MBC + 3, M8_closes)
end

local function mbc_connect()
  local ok, ret = pcall(ConnectMBC, MBC_HOST, MBC_PORT, MBC_G)
  if ok and ret == 0 then
    pcall(SetSlaverMBC, 1, MBC_G)
    pcall(SetTimeOutMBC, MBC_TIMEOUT, MBC_G)
    M8_conn, M8_broken = true, false
    M8_connects = M8_connects + 1
    wr(R_MBC + 2, M8_connects)
  else
    M8_gave_up = true                             -- до следующего выключения и включения
    mbc_state(2)
  end
end

local function mbc_read(addr)
  local ok, ret, data = pcall(ReadMBC, addr, "W", 1, MBC_G)
  -- при отказе pcall всё равно true, а в data мусор: смотрим только ret > 0
  if ok and type(ret) == "number" and ret > 0 and data then
    M8_mbc_ok, M8_fails = M8_mbc_ok + 1, 0
    return data[1]
  end
  M8_broken = true                                -- после отказа эта связь не годится
  M8_mbc_bad, M8_fails = M8_mbc_bad + 1, M8_fails + 1
  if M8_fails >= MBC_MAX_FAILS then M8_gave_up = true end
  mbc_state(3)
  if not M8_moving then wr(R_MBC + 4, M8_mbc_bad) end
  return nil
end

-- серия чтений в простое: длительность вызова меряет сервер ПК по своим часам
local function mbc_series()
  local done = 0
  for i = 1, MBC_SERIES_N do
    if mbc_read(MBC_SERIES_ADDR) == nil then break end
    done = i
  end
  wr(R_MBC + 5, done)
  M8_series = false
end

local function mbc_step()
  M8_c3 = M8_c3 + 1
  if ConnectMBC == nil or ReadMBC == nil or CloseMBC == nil then
    mbc_state(4)
    return
  end
  local on = M8_mbc_on and M8_running
  if on and not M8_mbc_was_on then
    M8_gave_up, M8_fails = false, 0
    mbc_state(0)
  end
  M8_mbc_was_on = on
  if M8_conn and not M8_moving and (not on or M8_broken) then   -- Close только пока рука стоит
    mbc_close()
    if not on then mbc_state(5) end
    return
  end
  if not on or M8_gave_up then return end
  if not M8_conn then
    if not M8_moving then mbc_connect() end       -- Connect только пока рука стоит
    return
  end
  if M8_broken then return end
  local value = mbc_read(MBC_ADDR)
  if value ~= nil and not M8_moving then
    if M8_mbc_state ~= 1 then wr(R_MBC + 1, value) end
    mbc_state(1)
    if M8_series then mbc_series() end
  end
end

function f3()
  local ok, err = pcall(mbc_step)
  if not ok then
    M8_gave_up = true
    mbc_state(3)
    print("x8: f3 " .. tostring(err))
  end
end

-- =====================  КОМАНДЫ f1  ================================
local function at_start()
  local c = pose()
  return c ~= nil and c.hand == boot.hand and same_place(c, boot, 1)
end

-- перед замеряемым ходом дать f3 подключиться (или признать, что не выйдет)
local function wait_mbc()
  if rd(C_MBC) ~= 1 then return end
  for _ = 1, 300 do
    tick()
    if M8_gave_up or M8_mbc_state == 4 then return end
    if M8_conn and not M8_broken and M8_mbc_state == 1 then return end
    if stop_seen() then return end
  end
end

-- возврат в старт: только по оси X и только если рука осталась на этой оси
local function go_home()
  wr(STEP, 55)
  local c = pose()
  if not c then return 5 end
  if same_place(c, boot, 0.05) then return 1 end
  local off = c.x - boot.x
  if abs(c.y - boot.y) > 1 or abs(c.z - boot.z) > 1 or abs(c.r - boot.r) > 1 or c.hand ~= boot.hand
     or off < -1 or off > MAX_OFF + 1 then
    return 5
  end
  if not set_speed(SPD) then return 2 end
  M8_moving = true
  local ok, err = true, nil
  if not stop_seen() then                         -- последняя проверка прямо перед командой
    ok, err = pcall(function() MovL(HOME) end)
  end
  if not ok then pcall(MotionStop) end
  local c2, calm = settle(false)
  M8_moving = false
  if not ok then wtext(err); return 2 end
  if M8_stopped then return 3 end
  if not calm then return 4 end
  if not same_place(c2, boot, 0.05) then          -- покой ещё не значит, что доехали
    M8_lost = true
    wtext("возврат не доехал до старта")
    return 5
  end
  return 1
end

local function run_chain()
  wr(STEP, 40)                                    -- внутри цепочки f1 ничего не пишет
  if not at_start() then return 5 end
  if not set_speed(SPD) then return 2 end
  wait_mbc()
  M8_moving = true
  wr(MOVING, 1)
  local pub, ans, c2, c3, mok, mbad = M8_pub, M8_ans, M8_c2, M8_c3, M8_mbc_ok, M8_mbc_bad
  local t0 = ms()
  local ok, err = pcall(function()
    for i = 1, #CHAIN do
      if stop_seen() then return end              -- после стопа отрезки не выдаются
      if i < #CHAIN then MovL(POOL_BASE + i, PASS()) else MovL(POOL_BASE + i) end
    end
  end)
  local t_ret = ms() - t0
  pub, ans, c2, c3 = M8_pub - pub, M8_ans - ans, M8_c2 - c2, M8_c3 - c3
  mok, mbad = M8_mbc_ok - mok, M8_mbc_bad - mbad
  if not ok then pcall(MotionStop) end
  wr(MOVING, 2)                                   -- дальше ПК не считает это «временем хода»
  local _, calm = settle(false)
  M8_moving = false
  wi32(R_CHAIN, t_ret)
  wr(R_CHAIN + 2, pub); wr(R_CHAIN + 3, ans)
  wi32(R_CHAIN + 4, mok); wr(R_CHAIN + 6, mbad)
  wr(R_CHAIN + 7, c2); wr(R_CHAIN + 8, c3)
  wr(MOVING, 0)
  if not ok then wtext(err); return 2 end
  if M8_stopped then return 3 end
  if not calm then return 4 end
  return 1
end

local function run_halt()
  wr(STEP, 50)
  for a = R_HALT, R_HALT + 4 do wr(a, 0) end
  if not at_start() then return 5 end
  if not set_speed(SPD) then return 2 end
  wait_mbc()
  M8_halt_hit, M8_halt_x = false, nil
  M8_moving, M8_haltable = true, true
  wr(MOVING, 1)
  local ok, err = pcall(function()
    if stop_seen() or M8_halt_hit then return end
    MovL(FAR)
  end)
  if not ok then pcall(MotionStop) end
  wr(MOVING, 2)
  local c, calm, confirm, step = settle(true)
  M8_haltable, M8_moving = false, false
  local seen = M8_halt_hit and M8_halt_x and (M8_halt_x - boot.x) or nil
  local rest = c and (c.x - boot.x) or nil
  if seen and rest then
    wr(R_HALT, 1)
    wr(R_HALT + 1, seen * 10)
    wr(R_HALT + 2, rest * 10)
    wr(R_HALT + 3, confirm)
    wr(R_HALT + 4, step)
  end
  wr(MOVING, 0)                                   -- по этой записи ПК меряет «стоп -> покой»
  if not ok then wtext(err); return 2 end
  if M8_stopped then return 3 end
  if not calm then return 4 end
  -- дальше не ездим: стоп увиден далеко от цели, а рука всё же дошла; или ход её не сдвинул
  if seen and seen <= FAR_OFF - 5 and rest >= FAR_OFF - 0.05 then return 6 end
  if rest < 0.5 then return 7 end
  return go_home()
end

-- цены в простое: чтение позы, запись регистров и сам TimerRead, каждая серия отдельно
local function run_costs()
  wr(STEP, 60)
  local t0 = ms()
  for _ = 1, GET_N do get(RobotX); get(RobotY); get(RobotZ); get(RobotRZ) end
  local t1 = ms()
  wr(R_COST, GET_N); wi32(R_COST + 1, t1 - t0)
  beat()
  t0 = ms()
  for _ = 1, WR_N do
    for k = 0, 4 do wr(SCRATCH + k, k) end
  end
  t1 = ms()
  wr(R_COST + 3, WR_N); wi32(R_COST + 4, t1 - t0)
  beat()
  t0 = ms()
  for _ = 1, TR_N do ms() end
  t1 = ms()
  wr(R_COST + 6, TR_N); wi32(R_COST + 7, t1 - t0)
  return 1
end

local function run_mbc_check()
  wr(STEP, 70)
  M8_series = true
  for _ = 1, 500 do
    if stop_seen() then M8_series = false; return 3 end
    tick()
    if M8_gave_up or M8_mbc_state == 4 or not M8_series then break end
  end
  M8_series = false
  wr(R_MBC, M8_mbc_state)
  return 1
end

local RUN = {[1] = run_chain, [2] = run_halt, [3] = run_costs, [4] = run_mbc_check}
local WHY = {[2] = "err", [3] = "stop", [4] = "unsettled", [5] = "moved"}

local function command_loop(last)
  while true do
    wr(STEP, 30)
    local seq = last
    while seq == last do
      if stop_seen() then return "stop" end
      tick()
      seq = rd(C_SEQ) or last
    end
    last = seq
    local kind = rd(C_KIND)
    if kind == 9 then return "ok" end
    local code = RUN[kind] and RUN[kind]() or 2
    wr(R_MBC, M8_mbc_state)                       -- в самом ходе f3 эти регистры не пишет
    wr(R_MBC + 4, M8_mbc_bad)
    wr(CODE, code)
    wr(DONE, seq)                                 -- номер ПОСЛЕ результатов
    if code ~= 1 then return WHY[code] or "err" end
  end
end

-- возврат в старт: только без стопа, без ошибки и по успокоившейся руке
local function finish(res)
  local ret
  if M8_stopped then
    ret = 2
  elseif M8_lost then
    ret = 4                                       -- возврат командовали, рука не доехала
  elseif res == "unsettled" then
    ret = 3
  elseif res ~= "ok" then
    ret = 6
  else
    wr(STEP, 90)
    local c = pose()
    if c and same_place(c, boot, 0.05) then
      ret = 5
    else
      local code = go_home()
      ret = code == 1 and 1 or (M8_stopped and 2 or 4)
    end
  end
  wr(R_RETURN, ret)
  pcall(Override, SPD)                            -- серво остаётся включённым: скорость низкая
end

local function idle_forever()
  while true do tick() end
end

function f1()
  local ok, err = pcall(function()
    wr(STATE, 1)
    print("x8: жду GO. После GO проба включит серво, робот поедет по X до +40 мм")
    while rd(GO) ~= 1 and not M8_task_err do
      stop_seen()
      tick()
    end
    if M8_task_err then refuse(12, M8_task_err); return end   -- f2 упала ещё до GO
    if stop_seen() then refuse(8); return end
    wr(STEP, 25)
    local now = pose()
    if not now then refuse(1); return end
    local why = start_reason(now)                 -- по фактической позе перед первым движением
    if why then refuse(why); return end
    if now.hand ~= boot.hand or not same_place(now, boot, 1) then refuse(6); return end
    if not servo_on() then return end
    local last = rd(C_SEQ) or 0                   -- до STATE=2: после него ПК уже шлёт команды
    wr(STATE, 2)
    local res = "err"
    local set, bad = pcall(function()
      PassMode("DISTANT", "PLON")
      SetOverlapDistance(0.5)
    end)
    if set then
      M8_running = true
      res = command_loop(last)
    else
      wtext(bad)
    end
    finish(res)
    M8_running = false                            -- f3 закроет соединение
    if M8_task_err then wr(R_REASON, 12); wtext(M8_task_err) end
    if M8_task_err or (res == "err" and not M8_stopped) then
      wr(R_ERRSTEP, rd(STEP) or 0)
      wr(STATE, 5)
    elseif res == "moved" then
      refuse(6)
    else
      wr(STEP, 99)
      wr(STATE, 3)
    end
    print("x8: конец")
  end)
  if not ok then
    M8_moving = false
    pcall(MotionStop)
    pcall(Override, SPD)
    wr(R_ERRSTEP, rd(STEP) or 0)
    wtext(err)
    wr(STATE, 5)
  end
  M8_running = false
  idle_forever()
end

-- =====================  СТАРТ  =====================================
local function start()
  for a = BASE, BASE + 0xFF do wr(a, 0) end
  wr(ID, PROBE)
  wr(STEP, 1)
  -- наличие сравнением с nil: каким type() отвечают встроенные функции, не доказано.
  -- Функции MBC не обязательны: без них пропускаются только клетки MBC.
  if MultiTask == nil or MovL == nil or MotionStop == nil or Override == nil or PASS == nil
     or PassMode == nil or SetOverlapDistance == nil or SetGlobalPoint == nil or WritePoint == nil
     or ReadPoint == nil or TimerOn == nil or TimerRead == nil or MultiReadModbus == nil then
    refuse(4)
    return false
  end
  wr(STEP, 2)
  boot = pose()
  if not boot then refuse(1); return false end
  wr(R_START, boot.x * 10); wr(R_START + 1, boot.y * 10); wr(R_START + 2, boot.z * 10); wr(R_START + 3, boot.r * 10)
  wr(R_STARTOK, 1)
  -- до объявления точек и до любой команды хода
  local why = start_reason(boot)
  if why then refuse(why); return false end
  if not offsets_ok() then refuse(3, "смещение цели вне 0..45 мм"); return false end
  wr(STEP, 10)
  if not (pcall(SpdL, 500) and pcall(AccL, 5000) and pcall(DecL, 5000)) then refuse(5); return false end
  pcall(SpdJ, 30); pcall(AccJ, 50); pcall(DecJ, 50)
  wr(STEP, 11)
  local ok, err = pcall(function()
    declare(HOME_ID, HOME, HOME, 0)
    declare(FAR_ID, FAR, FAR, FAR_OFF)
    for i = 1, #CHAIN do
      declare(POOL_BASE + i, "GL_PB" .. i, POOL_BASE + i, CHAIN[i])
    end
  end)
  if not ok then refuse(3, err); return false end
  pcall(TimerOn)
  wr(STEP, 20)
  return true
end

if start() then MultiTask(f1, f2, f3) end
