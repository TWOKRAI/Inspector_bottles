-- =====================================================================
--  Проба x4: MultiTask (S2, S3, S6). Самостоятельный main.lua. ЕСТЬ ДВИЖЕНИЕ.
--  Только Virtual Robot. Без GO ничего не двигается.
--  СЕРВО: после GO и проверок позы проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--  Функции нет или вызов бросил — отказ 14, ходов нет. Состояние серво платформа не отдаёт:
--  выключение из DRAStudio или по аварии проба не видит.
--
--  Что движется (только X от позы на старте программы, Y/Z/RZ не меняются):
--    S2: ход X+20 мм и назад, 10 %.
--    S3: 20 ходов старт <-> X+10 мм, 20 %.
--    S6: 9 цепочек по 50 отрезков MovL(PASS) до X+40 мм и обратно, 20 %.
--        Порядок слов, читаемых f2: 0, 30, 60, 0, 30, 60, 0, 30, 60.
--  STOP: регистр 0x1607 (любое ненулевое). После стопа ни одна команда хода не выдаётся.
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=4  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP  0x1603 HEARTBEAT  0x1604 GO  0x1607 STOP
--    0x1608 REASON (1 поза/рука, 2 край досягаемости, 3 точки, 4 нет функции, 5 скорость,
--           6 поза на GO не та, 7 точка не записалась, 8 STOP до GO, 12 ошибка задачи f2,
--           14 серво не включилось)
--    0x1609 STOPPED (1 STOP с ПК, 3 упала f2)  0x160A RETURN (1 вернулись, 2 стоп,
--           3 поза не успокоилась, 4 не вышло, 5 уже в старте, 6 ошибка)
--    0x160B STEP ошибки  0x160C..0x160F поза на старте X,Y,Z,RZ ×0.1  0x1610 поза записана
--    S2 простой: 0x1618 готово(1)  0x1619 i32 тики f2  0x161B i32 тики f3  0x161D i32 мс
--    S2 ход:     0x1620 код (1 замерено, 2 ошибка, 3 стоп, 4 не успокоилась)
--                0x1621 i32 тики f2 за MovL  0x1623 i32 тики f3  0x1625 i32 мс
--                0x1627 тика на полпути не было -> S3 и S6 пропущены (1)
--                0x1628 тиков f2 с рукой на полпути
--    S3: 0x1630 код (1 все ходы, 2 прервано, 9 идёт или оборвано)  0x1631 ходов
--        0x1632 i32 входов  0x1634 i32 выходов  0x1636 входов без выхода
--        0x1637 ходов, после которых f1 застала f2 внутри  0x1638 i32 макс. вход-выход, мс
--        0x163A вызовов f2, за время которых рука вошла в 3 мм от цели
--    S6: 9 строк по 8 регистров с 0x1640: +0 код (1 замерено, 2 ошибка, 3 стоп,
--        4 не успокоилась), +1 слов, +2 i32 мс до возврата последнего MovL,
--        +4 i32 мс до успокоения, +6 тиков f2, +7 полных чтений в f2
--    0x16E0..0x16FF текст ошибки
-- =====================================================================

local PROBE = 4
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local ERRTEXT = 0x16E0

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local PT_ID, PT_NAME = 81, "GL_PROBE"
local POOL_BASE, POOL_N = 100, 50
local MAX_SPD = 30                    -- %
local CHAIN_STEP = 16                 -- ×0.1 мм: 25 шагов = 40 мм от старта
local S2_OFF, S3_OFF, S3_MOVES = 200, 100, 20
local BODY_MS, BODY_CAP = 40, 200000  -- длинное тело f2
local NEAR = 30                       -- ×0.1 мм: «конец хода» для S3
local WORDS = {0, 30, 60, 0, 30, 60, 0, 30, 60}

-- общее состояние задач — глобалы, как в probe.lua
M4_c2, M4_c3, M4_hb = 0, 0, 0
M4_stopped, M4_moving, M4_long = false, false, false
M4_words, M4_reads = 0, 0
M4_open, M4_enter, M4_exit, M4_cut, M4_crossed, M4_max = false, 0, 0, 0, 0, 0
M4_tx = 0
M4_task_err = nil
M4_in_s2, M4_mid = false, 0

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
local function ms()
  local ok, v = pcall(TimerRead)
  if ok and type(v) == "number" then return v end
  return 0
end

-- поза ×0.1, как в probe.lua; nil, если хоть один геттер не ответил числом
local function pose()
  local function g(f)
    local ok, v = pcall(f)
    if ok and type(v) == "number" then return v end
    return nil
  end
  local x, y, z, r = g(RobotX), g(RobotY), g(RobotZ), g(RobotRZ)
  if not (x and y and z and r) then return nil end
  return {x = x * 10, y = y * 10, z = z * 10, r = r * 10, hand = g(RobotHand)}
end

local function same_place(a, b, tol)
  return abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol and abs(a.z - b.z) <= tol and abs(a.r - b.r) <= tol
end

local function set_xyz(pt, x, y, z)            -- ×0.1 -> мм; 4-ю ось не трогаем
  WritePoint(pt, "X", x / 10); WritePoint(pt, "Y", y / 10); WritePoint(pt, "Z", z / 10)
end

local function verify_point(pt, x, y, z, r)
  local want = {X = x / 10, Y = y / 10, Z = z / 10, RZ = r / 10}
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

-- STOP защёлкивается. Не прочитался регистр — тоже стоп: иначе его нельзя было бы выполнить.
local function stop_seen()
  if M4_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M4_stopped = true
    wr(R_STOPPED, 1)
  end
  return M4_stopped
end

local function tick()                          -- один тик ожидания в f1
  M4_hb = (M4_hb + 1) % 32768
  wr(HB, M4_hb)
  DELAY(0.01)
end

-- MovL возвращается раньше, чем рука доехала. Ждём 10 чтений подряд в пределах 0.05 мм
-- (поза в ходе обновляется около 15 раз в секунду). STOP выполняется и здесь.
local function settle()
  local ref, same, c = nil, 0, nil
  for _ = 1, 120 do
    if stop_seen() then pcall(MotionStop) end
    M4_hb = (M4_hb + 1) % 32768
    wr(HB, M4_hb)
    DELAY(0.025)
    c = pose()
    if c and ref and same_place(c, ref, 0.5) then
      same = same + 1
    else
      ref, same = c, c and 1 or 0
    end
    if same >= 10 then return c, true end
  end
  return c, false
end

local function set_speed(spd)
  if spd > MAX_SPD then return false end
  return (pcall(Override, spd))
end

-- один ход без PASS. Возврат: "ok" | "stop" | "err", текст
local function movl(target, spd)
  if not set_speed(spd) then return "err", "Override не задался" end
  M4_moving = true
  if stop_seen() then return "stop" end        -- последняя проверка прямо перед командой
  local ok, err = pcall(function() MovL(target) end)
  if not ok then return "err", tostring(err) end
  return "ok"
end

local function refuse(reason, text)
  wr(R_REASON, reason)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x4: ОТКАЗ " .. reason .. " " .. tostring(text or ""))
end

-- серво включаем сами. Геттера состояния нет: «успех» — только то, что вызов не бросил.
local function servo_on()
  local ok, err = pcall(function() RobotServoOn() end)
  if not ok then refuse(14, err) end
  return ok
end

-- цель вдоль X от позы старта; false — точка не записалась
local function aim(off)
  local x = boot.x + off
  local ok, err = pcall(set_xyz, PT_NAME, x, boot.y, boot.z)
  local bad = (not ok) and tostring(err) or verify_point(PT_NAME, x, boot.y, boot.z, boot.r)
  if not bad then return true end
  wr(R_REASON, 7)
  wtext(bad)
  return false
end

-- =====================  ЗАДАЧИ  ====================================
local function dist_to_target()
  local c = pose()
  if not c then return nil end
  return abs(c.x - M4_tx)
end

local function long_body()                     -- S3: маркеры входа и выхода
  if M4_open then M4_cut = M4_cut + 1 end
  M4_open = true
  M4_enter = M4_enter + 1
  local t0 = ms()
  local d0 = dist_to_target()
  local n = 0
  while ms() - t0 < BODY_MS and n < BODY_CAP do n = n + 1 end
  local d1 = dist_to_target()
  if d0 and d1 and d0 > NEAR and d1 <= NEAR then M4_crossed = M4_crossed + 1 end
  local dt = ms() - t0
  if dt > M4_max then M4_max = dt end
  M4_open = false
  M4_exit = M4_exit + 1
end

-- f2: без бесконечных циклов и DELAY. В Modbus не пишет (запись рвёт PASS), кроме стопа.
function f2()
  local ok, err = pcall(function()
    M4_c2 = M4_c2 + 1
    if stop_seen() and M4_moving then pcall(MotionStop) end
    local n = M4_words
    if n > 0 then
      local r = MultiReadModbus(BASE, n, "W")
      if type(r) == "table" and #r == n then M4_reads = M4_reads + 1 end
    end
    if M4_long then long_body() end
    if M4_in_s2 then                            -- S2: тик, пока рука на полпути?
      local c = pose()
      if c and c.x - boot.x > 10 and M4_tx - c.x > 10 then M4_mid = M4_mid + 1 end
    end
  end)
  if not ok then
    M4_task_err = tostring(err)
    M4_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

function f3()
  M4_c3 = M4_c3 + 1
end

-- =====================  ИЗМЕРЕНИЯ (f1)  ============================
-- Возврат каждой части: успокоилась ли рука, и можно ли идти дальше ("ok"|"stop"|"err"|"unsettled").
local function s2_idle()
  wr(STEP, 30)
  local a2, a3, t0 = M4_c2, M4_c3, ms()
  for _ = 1, 100 do tick() end
  wi32(0x1619, M4_c2 - a2)
  wi32(0x161B, M4_c3 - a3)
  wi32(0x161D, ms() - t0)
  wr(0x1618, 1)
end

local function s2_move()
  wr(STEP, 40)
  if not aim(S2_OFF) then return "err" end
  wr(STEP, 41)
  local a2, a3, t0 = M4_c2, M4_c3, ms()
  M4_tx, M4_mid, M4_in_s2 = boot.x + S2_OFF, 0, true
  local res, err = movl(PT_NAME, 10)
  M4_in_s2 = false
  local d2, d3, dt = M4_c2 - a2, M4_c3 - a3, ms() - t0
  local _, calm = settle()
  M4_moving = false
  wi32(0x1621, d2); wi32(0x1623, d3); wi32(0x1625, dt)
  if res == "err" then wtext(err); wr(0x1620, 2); return "err" end
  if M4_stopped then wr(0x1620, 3); return "stop" end
  if not calm then wr(0x1620, 4); return "unsettled" end
  wr(0x1628, M4_mid)
  wr(0x1620, 1)
  -- счёт тиков d2 захватывает и тики до самой команды MovL: доказательство — только тик на полпути
  if M4_mid == 0 then wr(0x1627, 1) end
  wr(STEP, 42)
  if not aim(0) then return "err" end
  res, err = movl(PT_NAME, 10)
  _, calm = settle()
  M4_moving = false
  if res == "err" then wtext(err); return "err" end
  if M4_stopped then return "stop" end
  if not calm then return "unsettled" end
  if M4_mid == 0 then return "deaf" end        -- f2 в ходе не тикает: STOP не выполнить
  return "ok"
end

local function s3_publish(moves, saw)
  wr(0x1631, moves)
  wi32(0x1632, M4_enter)
  wi32(0x1634, M4_exit)
  wr(0x1636, M4_cut)
  wr(0x1637, saw)
  wi32(0x1638, M4_max)
  wr(0x163A, M4_crossed)
end

local function s3_run()
  wr(STEP, 50)
  wr(0x1630, 9)
  local saw, moves, result = 0, 0, "ok"
  for i = 1, S3_MOVES do
    local off = (i % 2 == 1) and S3_OFF or 0
    if not aim(off) then result = "err"; break end
    M4_tx = boot.x + off
    wr(STEP, 51)
    M4_long = true
    local res, err = movl(PT_NAME, 20)
    M4_long = false
    if M4_open then saw = saw + 1 end
    local _, calm = settle()
    M4_moving = false
    if res == "err" then wtext(err); result = "err"; break end
    if M4_stopped then result = "stop"; break end
    if not calm then result = "unsettled"; break end
    moves = moves + 1
    s3_publish(moves, saw)
  end
  if M4_open then M4_cut = M4_cut + 1; M4_open = false end
  s3_publish(moves, saw)
  wr(0x1630, result == "ok" and 1 or 2)
  return result
end

local function s6_points()
  wr(STEP, 55)
  local half = POOL_N / 2
  for i = 1, POOL_N do
    local k = (i <= half) and i or (POOL_N - i)
    local x = boot.x + CHAIN_STEP * k
    local ok, err = pcall(set_xyz, POOL_BASE + i, x, boot.y, boot.z)
    local bad = verify_point(POOL_BASE + i, x, boot.y, boot.z, boot.r)
    if not ok or bad then
      wr(R_REASON, 7)
      wtext(bad or err)
      return false
    end
  end
  wr(STEP, 56)
  local ok, err = pcall(function()
    PassMode("DISTANT", "PLON")
    SetOverlapDistance(0.5)
  end)
  if not ok then wtext(err); return false end
  return true
end

local function s6_chain(k)
  local row = 0x1640 + 8 * (k - 1)
  local words = WORDS[k]
  wr(STEP, 60 + k)                             -- внутри цепочки STEP не пишем: запись рвёт PASS
  if not set_speed(20) then return "err" end
  M4_moving = true
  M4_reads = 0
  M4_words = words
  local a2, t0 = M4_c2, ms()
  local ok, err = pcall(function()
    for i = 1, POOL_N do
      if stop_seen() then return end           -- после стопа отрезки не выдаются
      if i < POOL_N then MovL(POOL_BASE + i, PASS()) else MovL(POOL_BASE + i) end
    end
  end)
  local t_ret = ms() - t0
  M4_words = 0
  local ticks, reads = M4_c2 - a2, M4_reads
  local _, calm = settle()
  local t_set = ms() - t0
  M4_moving = false
  wr(row + 1, words)
  wi32(row + 2, t_ret)
  wi32(row + 4, t_set)
  wr(row + 6, ticks)
  wr(row + 7, reads)
  if not ok then wr(row, 2); wtext(err); return "err" end
  if M4_stopped then wr(row, 3); return "stop" end
  if not calm then wr(row, 4); return "unsettled" end
  wr(row, 1)
  return "ok"
end

local function sequence()
  s2_idle()
  local res = s2_move()
  if res == "deaf" then
    print("x4: f2 во время хода не тикает — дальше не двигаемся (STOP было бы не выполнить)")
    return "ok"
  end
  if res ~= "ok" then return res end
  res = s3_run()
  if res ~= "ok" then return res end
  if not s6_points() then return "err" end
  for k = 1, #WORDS do
    res = s6_chain(k)
    if res ~= "ok" then return res end
  end
  return "ok"
end

-- возврат в старт: только без стопа, без ошибки и по успокоившейся руке
local function finish(res)
  local ret
  if M4_stopped then
    ret = 2
  elseif res == "unsettled" then
    ret = 3
  elseif res ~= "ok" then
    ret = 6
  else
    wr(STEP, 90)
    local c = pose()
    if c and same_place(c, boot, 0.5) then
      ret = 5
    elseif not aim(0) then
      ret = 4
    else
      local r = movl(PT_NAME, 10)
      local _, calm = settle()
      M4_moving = false
      ret = (r == "ok" and calm and not M4_stopped) and 1 or (M4_stopped and 2 or 4)
    end
  end
  wr(R_RETURN, ret)
  if ret == 1 or ret == 5 then
    pcall(Override, 100)
    pcall(DecL, 5000)
  end
end

local function idle_forever()
  while true do tick() end
end

function f1()
  local ok, err = pcall(function()
    wr(STATE, 1)
    print("x4: жду GO. После GO проба включит серво, робот поедет по X до +40 мм")
    while rd(GO) ~= 1 do
      stop_seen()
      tick()
    end
    if stop_seen() then refuse(8); return end
    local now = pose()
    if not now then refuse(1); return end
    if not same_place(now, boot, 10) then refuse(6); return end
    if not servo_on() then return end
    wr(STATE, 2)
    pcall(TimerOn)
    local res = sequence()
    finish(res)
    if M4_task_err then wr(R_REASON, 12); wtext(M4_task_err) end
    if M4_task_err or (res == "err" and not M4_stopped) then
      wr(R_ERRSTEP, rd(STEP) or 0)
      wr(STATE, 5)
    else
      wr(STEP, 99)
      wr(STATE, 3)
    end
    print("x4: конец")
  end)
  if not ok then
    pcall(MotionStop)
    wr(R_ERRSTEP, rd(STEP) or 0)
    wtext(err)
    wr(STATE, 5)
  end
  idle_forever()
end

-- =====================  СТАРТ  =====================================
local function start()
  for a = BASE, BASE + 0xFF do wr(a, 0) end
  wr(ID, PROBE)
  wr(STEP, 1)
  -- наличие сравнением с nil: каким type() отвечают встроенные функции, не доказано
  if MultiTask == nil or MovL == nil or MotionStop == nil or Override == nil or PASS == nil
     or PassMode == nil or SetOverlapDistance == nil or SetGlobalPoint == nil or WritePoint == nil
     or ReadPoint == nil or TimerOn == nil or TimerRead == nil or MultiReadModbus == nil then
    refuse(4)
    return false
  end
  wr(STEP, 2)
  boot = pose()
  if not boot or boot.hand == nil then refuse(1); return false end
  wr(R_START, boot.x); wr(R_START + 1, boot.y); wr(R_START + 2, boot.z); wr(R_START + 3, boot.r)
  wr(R_STARTOK, 1)
  -- край досягаемости: (|x|+50, |y|+50) не дальше 590 мм; до SetGlobalPoint (рука вытянута -> отказ)
  if (abs(boot.x) + 500) ^ 2 + (abs(boot.y) + 500) ^ 2 > 5900 ^ 2 then refuse(2); return false end
  wr(STEP, 10)
  if not (pcall(SpdL, 500) and pcall(AccL, 5000) and pcall(DecL, 5000)) then refuse(5); return false end
  pcall(SpdJ, 30); pcall(AccJ, 50); pcall(DecJ, 50)
  wr(STEP, 11)
  local ok, err = pcall(function()
    SetGlobalPoint(PT_ID, PT_NAME, boot.x / 10, boot.y / 10, boot.z / 10, boot.r / 10, boot.hand, 0, 0, POSTURE)
    for i = 1, POOL_N do
      SetGlobalPoint(POOL_BASE + i, "GL_PB" .. i, boot.x / 10, boot.y / 10, boot.z / 10, boot.r / 10, boot.hand, 0, 0, POSTURE)
    end
  end)
  if not ok then refuse(3, err); return false end
  wr(STEP, 20)
  return true
end

if start() then MultiTask(f1, f2, f3) end
