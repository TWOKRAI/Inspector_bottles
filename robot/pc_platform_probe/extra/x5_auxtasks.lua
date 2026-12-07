-- =====================================================================
--  Проба x5: AuxTasks (S4). Самостоятельный main.lua. ЕСТЬ ДВИЖЕНИЕ.
--  Только Virtual Robot. Без GO ничего не двигается.
--  СЕРВО: после GO и проверок позы проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--  Функции нет или вызов бросил — отказ 14, ходов нет. Состояние серво платформа не отдаёт:
--  выключение из DRAStudio или по аварии проба не видит.
--
--  Что движется (только X от позы на старте программы):
--    пробный ход X+10 мм и назад, 5 %;
--    ход X+40 мм (10 %) и назад — только если задача 2 получила тик, пока рука была в пути
--    (иначе STOP во время хода выполнить нечем).
--  Потом без движения: while 200 мс внутри задачи 2, затем DELAY(0.3) внутри задачи 2.
--  STOP: регистр 0x1607. Выполняется во время хода, только если AuxTasks даёт задаче 2
--  тики во время MovL — это и есть вопрос пробы. Быстрый стоп — кнопка Stop в DRAStudio.
--  Движение только из первой функции (RL 11.2). Если AuxTasks перезапускает f1 с начала,
--  второй раз не двигаемся.
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=5  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP  0x1603 HEARTBEAT  0x1604 GO  0x1607 STOP
--    0x1608 REASON (как в x4; 11 — f1 перезапущена с начала)  0x1609 STOPPED  0x160A RETURN
--    0x160B STEP ошибки  0x160C..0x160F поза на старте ×0.1  0x1610 поза записана
--    простой: 0x1618 готово(1)  0x1619 i32 тики задачи 2  0x161B i32 тики задачи 3  0x161D i32 мс
--    2 строки по 10 регистров с 0x1620 (пробный ход, длинный ход): +0 код (1 замерено,
--    2 ошибка, 3 стоп, 4 не успокоилась, 5 пропущен), +1 i32 тики задачи 2 за MovL,
--    +3 i32 тики задачи 3, +5 i32 мс, +7 тиков задачи 2 с рукой на полпути
--    0x1638 сколько раз f1 вошла заново после начала прогона
--    while: 0x1640 код (1 замерено, 2 задача 2 не вызвалась, 9 вошли и не вышли)
--           +1 i32 тики f1 за цикл, +3 i32 тики задачи 3, +5 i32 мс цикла, +7 i32 проходов
--    DELAY: 0x1650 код (те же)  +1 i32 тики f1, +3 i32 тики задачи 3, +5 i32 мс
--    0x16E0..0x16FF текст ошибки
-- =====================================================================

local PROBE = 5
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local ERRTEXT = 0x16E0

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local PT_ID, PT_NAME = 81, "GL_PROBE"
local MAX_SPD = 30                    -- %
local CANARY_OFF, LONG_OFF = 100, 400 -- ×0.1 мм
local LOOP_MS, LOOP_CAP = 200, 2000000

M5_hb, M5_c1, M5_c2, M5_c3 = 0, 0, 0, 0
M5_stopped, M5_moving = false, false
M5_started, M5_done, M5_restarts = false, false, 0
M5_in_movl, M5_mid, M5_tx = false, 0, 0
M5_req, M5_in_task, M5_f1_in, M5_f3_in, M5_task_done = 0, false, 0, 0, false
M5_task_err = nil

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
  if M5_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M5_stopped = true
    wr(R_STOPPED, 1)
  end
  return M5_stopped
end

local function tick()                          -- один тик ожидания в f1
  M5_hb = (M5_hb + 1) % 32768
  wr(HB, M5_hb)
  DELAY(0.01)
end

-- MovL возвращается раньше, чем рука доехала. Ждём 10 чтений подряд в пределах 0.05 мм
-- (поза в ходе обновляется около 15 раз в секунду). STOP выполняется и здесь.
local function settle()
  local ref, same, c = nil, 0, nil
  for _ = 1, 120 do
    if stop_seen() then pcall(MotionStop) end
    M5_hb = (M5_hb + 1) % 32768
    wr(HB, M5_hb)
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
  M5_moving = true
  if stop_seen() then return "stop" end        -- последняя проверка прямо перед командой
  local ok, err = pcall(function() MovL(target) end)
  if not ok then return "err", tostring(err) end
  return "ok"
end

local function refuse(reason, text)
  wr(R_REASON, reason)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x5: ОТКАЗ " .. reason .. " " .. tostring(text or ""))
end

-- серво включаем сами. Геттера состояния нет: «успех» — только то, что вызов не бросил.
local function servo_on()
  local ok, err = pcall(function() RobotServoOn() end)
  if not ok then refuse(14, err) end
  return ok
end

local function idle_tick()                     -- тик f1 вне движения
  M5_c1 = M5_c1 + 1
  if M5_in_task then M5_f1_in = M5_f1_in + 1 end
  tick()
end

-- опыты внутри задачи 2: оба ограничены по времени
local function while_test()
  wr(0x1640, 9)
  M5_f1_in, M5_f3_in = 0, 0
  M5_in_task = true
  local t0, n = ms(), 0
  while ms() - t0 < LOOP_MS and n < LOOP_CAP do
    n = n + 1
    if n % 100 == 0 and stop_seen() then break end
  end
  M5_in_task = false
  wi32(0x1641, M5_f1_in); wi32(0x1643, M5_f3_in); wi32(0x1645, ms() - t0); wi32(0x1647, n)
  wr(0x1640, 1)
  M5_task_done = true
end

local function delay_test()
  wr(0x1650, 9)
  M5_f1_in, M5_f3_in = 0, 0
  M5_in_task = true
  local t0 = ms()
  DELAY(0.3)
  M5_in_task = false
  wi32(0x1651, M5_f1_in); wi32(0x1653, M5_f3_in); wi32(0x1655, ms() - t0)
  wr(0x1650, 1)
  M5_task_done = true
end

function f2()
  local ok, err = pcall(function()
    M5_c2 = M5_c2 + 1
    if stop_seen() and M5_moving then pcall(MotionStop) end
    if M5_in_movl then                          -- рука действительно в пути?
      local c = pose()
      if c and c.x - boot.x > 10 and M5_tx - c.x > 10 then M5_mid = M5_mid + 1 end
    end
    local req = M5_req
    M5_req = 0
    if req == 1 then while_test() elseif req == 2 then delay_test() end
  end)
  if not ok then
    M5_task_err = tostring(err)
    M5_in_task = false
    M5_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

function f3()
  M5_c3 = M5_c3 + 1
  if M5_in_task then M5_f3_in = M5_f3_in + 1 end
end

local function aim(off)
  local x = boot.x + off
  local ok, err = pcall(set_xyz, PT_NAME, x, boot.y, boot.z)
  local bad = (not ok) and tostring(err) or verify_point(PT_NAME, x, boot.y, boot.z, boot.r)
  if not bad then return true end
  wr(R_REASON, 7)
  wtext(bad)
  return false
end

local function back(spd)
  if not aim(0) then return "err" end
  local c = pose()
  if c and same_place(c, boot, 0.5) then return "ok" end
  wr(STEP, 45)
  local res, err = movl(PT_NAME, spd)
  local _, calm = settle()
  M5_moving = false
  if res == "err" then wtext(err); return "err" end
  if M5_stopped then return "stop" end
  if not calm then return "unsettled" end
  return "ok"
end

local function out_move(i, off, spd)
  local row = 0x1620 + 10 * (i - 1)
  wr(STEP, 40 + 10 * (i - 1))
  if not aim(off) then return "err" end
  M5_tx = boot.x + off
  wr(STEP, 41 + 10 * (i - 1))
  M5_mid = 0
  local a2, a3, t0 = M5_c2, M5_c3, ms()
  M5_in_movl = true
  local res, err = movl(PT_NAME, spd)
  M5_in_movl = false
  local d2, d3, dt = M5_c2 - a2, M5_c3 - a3, ms() - t0
  local _, calm = settle()
  M5_moving = false
  wi32(row + 1, d2); wi32(row + 3, d3); wi32(row + 5, dt); wr(row + 7, M5_mid)
  if res == "err" then wr(row, 2); wtext(err); return "err" end
  if M5_stopped then wr(row, 3); return "stop" end
  if not calm then wr(row, 4); return "unsettled" end
  wr(row, 1)
  return "ok"
end

local function ask_task(kind)                  -- попросить задачу 2 и ждать, не дольше 300 тиков
  M5_task_done = false
  M5_req = kind
  for _ = 1, 300 do
    idle_tick()
    if M5_task_done or stop_seen() then break end
  end
  M5_req = 0
end

local function motion_part()
  wr(STEP, 30)
  local a2, a3, t0 = M5_c2, M5_c3, ms()
  for _ = 1, 100 do idle_tick() end
  wi32(0x1619, M5_c2 - a2); wi32(0x161B, M5_c3 - a3); wi32(0x161D, ms() - t0)
  wr(0x1618, 1)
  local res = out_move(1, CANARY_OFF, 5)
  if res ~= "ok" then return res end
  local seen = M5_mid > 0
  res = back(5)
  if res ~= "ok" then return res end
  if not seen then
    wr(0x162A, 5)
    print("x5: задача 2 в ходе не тикала — длинный ход пропущен")
    return "ok"
  end
  res = out_move(2, LONG_OFF, 10)
  if res ~= "ok" then return res end
  return back(10)
end

local function run()
  local res = motion_part()
  local ret
  if M5_stopped then ret = 2
  elseif res == "unsettled" then ret = 3
  elseif res ~= "ok" then ret = 6
  else
    local c = pose()
    ret = (c and same_place(c, boot, 0.5)) and 1 or 4
  end
  wr(R_RETURN, ret)
  if ret == 1 then
    pcall(Override, 100)
    pcall(DecL, 5000)
  end
  -- опыты без движения; самые рискованные — последними
  if ret == 1 and not M5_stopped then
    wr(STEP, 80)
    ask_task(1)
    if rd(0x1640) == 0 then wr(0x1640, 2) end
    if not stop_seen() then
      wr(STEP, 90)
      ask_task(2)
      if rd(0x1650) == 0 then wr(0x1650, 2) end
    end
  end
  if M5_task_err then wr(R_REASON, 12); wtext(M5_task_err) end
  if M5_task_err or (res == "err" and not M5_stopped) then
    wr(R_ERRSTEP, rd(STEP) or 0)
    wr(STATE, 5)
  else
    wr(STEP, 99)
    wr(STATE, 3)
  end
  print("x5: конец")
end

function f1()
  if M5_done then idle_tick(); return end
  if M5_started then                           -- f1 вошла заново: второй раз не двигаемся
    M5_restarts = M5_restarts + 1
    wr(0x1638, M5_restarts)
    pcall(MotionStop)
    wr(R_REASON, 11)
    wr(STATE, 5)
    M5_done = true
    return
  end
  wr(STATE, 1)
  print("x5: жду GO. После GO проба включит серво, робот поедет по X до +40 мм")
  while rd(GO) ~= 1 do
    stop_seen()
    idle_tick()
  end
  M5_started = true
  if stop_seen() then refuse(8); M5_done = true; return end
  local now = pose()
  if not now then refuse(1); M5_done = true; return end
  if not same_place(now, boot, 10) then refuse(6); M5_done = true; return end
  if not servo_on() then M5_done = true; return end
  wr(STATE, 2)
  pcall(TimerOn)
  run()
  M5_done = true
end

-- =====================  СТАРТ  =====================================
local function start()
  for a = BASE, BASE + 0xFF do wr(a, 0) end
  wr(ID, PROBE)
  wr(STEP, 1)
  -- наличие сравнением с nil: каким type() отвечают встроенные функции, не доказано
  if AuxTasksAdd == nil or AuxTasks == nil or MovL == nil or MotionStop == nil or Override == nil or SetGlobalPoint == nil or WritePoint == nil or ReadPoint == nil or TimerOn == nil or TimerRead == nil then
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
  end)
  if not ok then refuse(3, err); return false end
  wr(STEP, 20)
  return true
end

if start() then
  AuxTasksAdd(f1, f2, f3)
  while true do AuxTasks() end
end
