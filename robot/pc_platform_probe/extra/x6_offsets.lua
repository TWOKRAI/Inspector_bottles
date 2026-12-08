-- =====================================================================
--  Проба x6: MovL(точка + X()) (S5, только ось X). Самостоятельный main.lua. ЕСТЬ ДВИЖЕНИЕ.
--  Только Virtual Robot. Без GO ничего не двигается.
--  СЕРВО: после GO и проверок позы проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--  Функции нет или вызов бросил — отказ 14, ходов нет. Состояние серво платформа не отдаёт:
--  выключение из DRAStudio или по аварии проба не видит.
--
--  Что движется: 8 прямых ходов ТОЛЬКО ПО X от позы на старте программы, после каждого
--  возврат в старт. Y, Z, RZ не меняются. Смещения X, мм: 2, 10, 12.3, 0.35 — сначала без
--  PASS, потом с PASS. Скорость 10 %. Смещения по Y, Z и RZ эта проба НЕ мерит: прежний
--  вариант с (10,-5,+4,3) ушёл в аварию на VRC при Z=0 (причина не подтверждена).
--  Если поза уйдёт дальше 50 мм (или 10° по RZ) от старта, f2 останавливает ход.
--  STOP: регистр 0x1607 (любое ненулевое). После стопа ни одна команда хода не выдаётся.
--  Поза не успокоилась -> строка недействительна, дальше не двигаемся.
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=6  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP  0x1603 HEARTBEAT  0x1604 GO  0x1607 STOP
--    0x1608 REASON (как в x4)  0x1609 STOPPED (1 STOP с ПК, 2 выход из оболочки, 3 упала f2)
--    0x160A RETURN (1 вернулись, 2 стоп, 3 не успокоилась, 4 не вышло, 5 уже в старте, 6 ошибка)
--    0x160B STEP ошибки  0x160C..0x160F поза на старте ×0.1  0x1610 поза записана
--    8 строк по 20 регистров с 0x1620: +0 код (1 действительна, 2 MovL ошибка,
--    3 не успокоилась, 4 стоп, 5 поза не читается, 6 смещение не построилось),
--    +1 PASS, +2 четыре i32 «задано» X,Y,Z,RZ ×0.001 (Y,Z,RZ — старт), +10 «пришли» ×0.001,
--    +18 i32 мс от команды до конца ожидания
--    0x16E0..0x16FF текст последней ошибки
-- =====================================================================

local PROBE = 6
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local ERRTEXT = 0x16E0

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local PT_ID, PT_NAME = 81, "GL_PROBE"
local MAX_SPD = 30                    -- %
local ENV_XYZ, ENV_RZ = 500, 100      -- ×0.1: 50 мм и 10°
local OFFS = {2, 10, 12.3, 0.35}       -- мм, только по X

M6_hb = 0
M6_stopped, M6_moving = false, false
M6_task_err = nil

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
  if M6_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M6_stopped = true
    wr(R_STOPPED, 1)
  end
  return M6_stopped
end

local function tick()                          -- один тик ожидания в f1
  M6_hb = (M6_hb + 1) % 32768
  wr(HB, M6_hb)
  DELAY(0.01)
end

-- MovL возвращается раньше, чем рука доехала. Ждём 10 чтений подряд в пределах 0.05 мм
-- (поза в ходе обновляется около 15 раз в секунду). STOP выполняется и здесь.
local function settle()
  local ref, same, c = nil, 0, nil
  for _ = 1, 120 do
    if stop_seen() then pcall(MotionStop) end
    M6_hb = (M6_hb + 1) % 32768
    wr(HB, M6_hb)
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
  M6_moving = true
  if stop_seen() then return "stop" end        -- последняя проверка прямо перед командой
  local ok, err = pcall(function() MovL(target) end)
  if not ok then return "err", tostring(err) end
  return "ok"
end

local function refuse(reason, text)
  wr(R_REASON, reason)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x6: ОТКАЗ " .. reason .. " " .. tostring(text or ""))
end

-- серво включаем сами. Геттера состояния нет: «успех» — только то, что вызов не бросил.
local function servo_on()
  local ok, err = pcall(function() RobotServoOn() end)
  if not ok then refuse(14, err) end
  return ok
end

-- оболочка: поза дальше 50 мм / 10° от старта — стоп (смысл смещений платформы не проверен)
local function guard()
  if not M6_moving then return end
  local c = pose()
  if c and abs(c.x - boot.x) <= ENV_XYZ and abs(c.y - boot.y) <= ENV_XYZ and abs(c.z - boot.z) <= ENV_XYZ
     and abs(c.r - boot.r) <= ENV_RZ then return end
  if not M6_stopped then
    M6_stopped = true
    wr(R_STOPPED, 2)
  end
  pcall(MotionStop)
end

function f2()
  local ok, err = pcall(function()
    if stop_seen() and M6_moving then pcall(MotionStop) end
    guard()
  end)
  if not ok then
    M6_task_err = tostring(err)
    M6_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

local function to_start()
  local ok, err = pcall(set_xyz, PT_NAME, boot.x, boot.y, boot.z)
  local bad = (not ok) and tostring(err) or verify_point(PT_NAME, boot.x, boot.y, boot.z, boot.r)
  if bad then wr(R_REASON, 7); wtext(bad); return "err" end
  local c = pose()
  if c and same_place(c, boot, 0.5) then return "ok", true end
  local res, e = movl(PT_NAME, 10)
  local _, calm = settle()
  guard()
  M6_moving = false
  if res == "err" then wtext(e); return "err" end
  if M6_stopped then return "stop" end
  if not calm then return "unsettled" end
  return "ok"
end

local function put4(addr, a, b, c, d)          -- мм и ° -> i32 ×0.001
  wi32(addr, a * 1000); wi32(addr + 2, b * 1000); wi32(addr + 4, c * 1000); wi32(addr + 6, d * 1000)
end

-- одна строка: "ok" | "stop" | "unsettled" | "err"
local function row_run(i, off, with_pass)
  local row = 0x1620 + 20 * (i - 1)
  wr(row + 1, with_pass and 1 or 0)
  put4(row + 2, boot.x / 10 + off, boot.y / 10, boot.z / 10, boot.r / 10)
  wr(STEP, 100 + i)
  local okb, target = pcall(function()
    return PT_NAME + X(off)
  end)
  if not okb then wr(row, 6); wtext(target); return "ok" end
  if not set_speed(10) then return "err" end
  M6_moving = true
  if stop_seen() then M6_moving = false; wr(row, 4); return "stop" end
  wr(STEP, 120 + i)
  local t0 = ms()
  local ok, err = pcall(function()
    if with_pass then MovL(target, PASS()) else MovL(target) end
  end)
  local c, calm = settle()                     -- позу читаем только после успокоения
  guard()
  M6_moving = false
  wi32(row + 18, ms() - t0)
  if c then put4(row + 10, c.x / 10, c.y / 10, c.z / 10, c.r / 10) end
  local code, res = 1, "ok"
  if not ok then code = 2; wtext(err) end
  if M6_stopped then code, res = 4, "stop"
  elseif not c then code, res = 5, "unsettled"
  elseif not calm then code, res = 3, "unsettled" end
  wr(row, code)
  return res
end

local function sequence()
  local ok, err = pcall(function()
    PassMode("DISTANT", "PLON")
    SetOverlapDistance(0.5)
  end)
  if not ok then wtext(err); return "err" end
  for i = 1, 2 * #OFFS do
    local with_pass = i > #OFFS
    local off = OFFS[(i - 1) % #OFFS + 1]
    local res = row_run(i, off, with_pass)
    if res ~= "ok" then return res end
    wr(STEP, 140 + i)
    res = to_start()
    if res ~= "ok" then return res end
  end
  return "ok"
end

local function finish(res)
  local ret
  if M6_stopped then ret = 2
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
end

local function idle_forever()
  while true do tick() end
end

function f1()
  local ok, err = pcall(function()
    wr(STATE, 1)
    print("x6: жду GO. После GO проба включит серво, робот поедет только по X, до +12.3 мм")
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
    if M6_task_err then wr(R_REASON, 12); wtext(M6_task_err) end
    if M6_task_err or (res == "err" and not M6_stopped) then
      wr(R_ERRSTEP, rd(STEP) or 0)
      wr(STATE, 5)
    else
      wr(STEP, 199)
      wr(STATE, 3)
    end
    print("x6: конец")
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
  if MultiTask == nil or MovL == nil or MotionStop == nil or Override == nil or PASS == nil or PassMode == nil or SetOverlapDistance == nil or SetGlobalPoint == nil or WritePoint == nil or ReadPoint == nil or TimerOn == nil or TimerRead == nil or X == nil then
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

if start() then MultiTask(f1, f2) end
