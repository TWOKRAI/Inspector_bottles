-- =====================================================================
--  Проба x7: MovL в недостижимую точку под pcall (S10). Самостоятельный main.lua.
--  ЕСТЬ ДВИЖЕНИЕ. Только Virtual Robot. ЗАПУСКАТЬ ПОСЛЕДНЕЙ из всех проб.
--  Без GO ничего не двигается.
--  СЕРВО: после GO и проверок позы проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--  Функции нет или вызов бросил — отказ 14, ходов нет. Состояние серво платформа не отдаёт:
--  выключение из DRAStudio или по аварии проба не видит.
--
--  Что движется: сначала пробный ход X+10 мм и назад (5 %): за него f2 обязана получить
--  тик, пока рука на полпути, иначе отказ 13. Потом один MovL к точке на радиусе 700 мм
--  (досягаемость 600) в текущем направлении от основания, тот же Z и RZ, 5 %. Сторож в f2
--  останавливает ход, если поза ушла от старта больше чем на 50 мм; после сторожа или STOP
--  возврата нет. РУКА ОСТАЁТСЯ В СТОРОНЕ: возможно, оператору придётся вернуть её вручную
--  (Jog), иначе x4..x7 откажут с причиной 2 (близко к краю досягаемости).
--  Точка 81 после MovL при любом исходе возвращается в позу старта.
--  Если рука сдвинулась, стопа не было и поза успокоилась — возврат в старт.
--  Сторож работает, только пока f2 получает тики; без тиков в простое проба откажет.
--  STOP: регистр 0x1607 (любое ненулевое).
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=7  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP (70 — внутри MovL: не вернулся и не бросил)  0x1603 HEARTBEAT (f1 и f2)
--    0x1604 GO  0x1607 STOP
--    0x1608 REASON (как в x4; 9 радиус старта < 100 мм; 10 сторож не тикает; 13 нет тика на полпути)
--    0x1609 STOPPED (1 STOP с ПК, 2 сторож, 3 упала f2)  0x160A RETURN
--    0x160B STEP ошибки  0x160C..0x160F поза на старте ×0.1  0x1610 поза записана
--    0x1618 точка записана (1 да, 2 нет — ход не выдавался)
--    0x1619 исход MovL (0 не вернулся или не дошли, 1 вернулся, 2 бросил ошибку)
--    0x161A сторож (1 ушла дальше 50 мм, 2 поза не читалась)
--    0x161C, 0x161E i32 цель X, Y ×0.001
--    0x1620 четыре i32 поза до ×0.001  0x1628 есть(1)
--    0x1630 четыре i32 поза после ×0.001  0x1638 (1 успокоилась, 2 нет)
--    0x163A i32 мс MovL  0x163C макс. уход от старта ×0.1 мм  0x163D тиков f2 внутри MovL
--    0x163E из них с рукой дальше 1 мм от старта
--    0x1640 пробный ход (1 тик на полпути был, 2 не было)  0x1641 таких тиков
--    0x16E0..0x16FF текст ошибки MovL (или записи точки)
-- =====================================================================

local PROBE = 7
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local ERRTEXT = 0x16E0

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local PT_ID, PT_NAME = 81, "GL_PROBE"
local MAX_SPD = 30                    -- %
local TARGET_R, LIMIT = 7000, 500     -- ×0.1 мм: радиус цели 700 мм, уход не дальше 50 мм
local CANARY = 100                    -- ×0.1 мм: пробный ход по X

M7_hb, M7_c2 = 0, 0
M7_stopped, M7_moving, M7_watch = false, false, false
M7_trip, M7_far = 0, 0
M7_task_err = nil
M7_in_canary, M7_canary_tx, M7_mid = false, 0, 0
M7_in_movl, M7_movl_ticks, M7_movl_mid = false, 0, 0
M7_far_point = false                  -- точка 81 сейчас на радиусе 700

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
  if M7_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M7_stopped = true
    wr(R_STOPPED, 1)
  end
  return M7_stopped
end

local function tick()                          -- один тик ожидания в f1
  M7_hb = (M7_hb + 1) % 32768
  wr(HB, M7_hb)
  DELAY(0.01)
end

-- MovL возвращается раньше, чем рука доехала. Ждём 10 чтений подряд в пределах 0.05 мм
-- (поза в ходе обновляется около 15 раз в секунду). STOP выполняется и здесь.
local function settle()
  local ref, same, c = nil, 0, nil
  for _ = 1, 120 do
    if stop_seen() then pcall(MotionStop) end
    M7_hb = (M7_hb + 1) % 32768
    wr(HB, M7_hb)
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
  M7_moving = true
  if stop_seen() then return "stop" end        -- последняя проверка прямо перед командой
  local ok, err = pcall(function() MovL(target) end)
  if not ok then return "err", tostring(err) end
  return "ok"
end

local function refuse(reason, text)
  wr(R_REASON, reason)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x7: ОТКАЗ " .. reason .. " " .. tostring(text or ""))
end

-- серво включаем сами. Геттера состояния нет: «успех» — только то, что вызов не бросил.
local function servo_on()
  local ok, err = pcall(function() RobotServoOn() end)
  if not ok then refuse(14, err) end
  return ok
end

local function trip(kind)
  if M7_trip == 0 then
    M7_trip = kind
    wr(0x161A, kind)
    if not M7_stopped then
      M7_stopped = true
      wr(R_STOPPED, 2)
    end
  end
end

-- сторож: расстояние от старта по X, Y, Z. Поза не читается — тоже стоп.
local function watch()
  if not M7_watch then return end
  local c = pose()
  if not c then
    trip(2)
  else
    local d = ((c.x - boot.x) ^ 2 + (c.y - boot.y) ^ 2 + (c.z - boot.z) ^ 2) ^ 0.5
    if d > M7_far then M7_far = d; wr(0x163C, d) end
    if d > LIMIT then trip(1) end
  end
  if M7_trip ~= 0 then pcall(MotionStop) end
end

function f2()
  local ok, err = pcall(function()
    M7_c2 = M7_c2 + 1
    if M7_watch then                            -- f1 стоит в MovL: пульс растит f2
      M7_hb = (M7_hb + 1) % 32768
      wr(HB, M7_hb)
    end
    if stop_seen() and M7_moving then pcall(MotionStop) end
    if M7_in_canary then                        -- пробный ход: тик, пока рука на полпути?
      local c = pose()
      if c and c.x - boot.x > 10 and M7_canary_tx - c.x > 10 then M7_mid = M7_mid + 1 end
    end
    if M7_in_movl then                          -- тики строго внутри MovL в недостижимую точку
      M7_movl_ticks = M7_movl_ticks + 1
      local c = pose()
      if c and (abs(c.x - boot.x) > 10 or abs(c.y - boot.y) > 10 or abs(c.z - boot.z) > 10) then
        M7_movl_mid = M7_movl_mid + 1
      end
    end
    watch()
  end)
  if not ok then
    M7_task_err = tostring(err)
    M7_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

local function put_pose(addr, c)               -- ×0.1 -> i32 ×0.001
  wi32(addr, c.x * 100); wi32(addr + 2, c.y * 100); wi32(addr + 4, c.z * 100); wi32(addr + 6, c.r * 100)
end

local function point_to(x, y)
  local ok, err = pcall(set_xyz, PT_NAME, x, y, boot.z)
  return (not ok) and tostring(err) or verify_point(PT_NAME, x, y, boot.z, boot.r)
end

local function idle_forever()
  while true do tick() end
end

-- общий выход: код возврата, скорость, состояние (упавшая f2 -> 5)
local function leave(state, ret)
  wr(R_RETURN, ret)
  if ret == 1 or ret == 5 then
    pcall(Override, 100)
    pcall(DecL, 5000)
  end
  if M7_task_err then
    wr(R_REASON, 12)
    wtext(M7_task_err)
    wr(R_ERRSTEP, rd(STEP) or 0)
    wr(STATE, 5)
  else
    if state == 3 then wr(STEP, 99) end
    wr(STATE, state)
  end
end

-- пробный ход X+10 мм и назад. true — f2 получила тик, пока рука была на полпути.
local function canary()
  wr(STEP, 40)
  local x = boot.x + CANARY
  local bad = point_to(x, boot.y)
  if bad then point_to(boot.x, boot.y); refuse(7, bad); return false end
  M7_canary_tx, M7_in_canary = x, true
  wr(STEP, 41)
  local r, err = movl(PT_NAME, 5)
  M7_in_canary = false
  local _, calm = settle()
  M7_moving = false
  wr(0x1641, M7_mid)
  bad = point_to(boot.x, boot.y)
  if r == "err" then wtext(err); leave(5, 6); return false end
  if M7_stopped then leave(3, 2); return false end
  if not calm then leave(3, 3); return false end
  if bad then wtext(bad); leave(3, 4); return false end
  wr(STEP, 45)
  r = movl(PT_NAME, 5)
  _, calm = settle()
  M7_moving = false
  if M7_stopped then leave(3, 2); return false end
  if r ~= "ok" or not calm then leave(3, 4); return false end
  if M7_mid == 0 then                           -- сторож на ходу не доказан: дальше нельзя
    wr(0x1640, 2)
    refuse(13)
    pcall(Override, 100)
    pcall(DecL, 5000)
    return false
  end
  wr(0x1640, 1)
  return true
end

local function probe_move()
  local before = pose()
  if not before then refuse(1); return end
  if not same_place(before, boot, 10) then refuse(6); return end
  if not servo_on() then return end
  wr(STATE, 2)
  pcall(TimerOn)
  put_pose(0x1620, before)
  wr(0x1628, 1)
  if not canary() then return end
  local r0 = (boot.x ^ 2 + boot.y ^ 2) ^ 0.5
  local tx, ty = boot.x * TARGET_R / r0, boot.y * TARGET_R / r0
  wi32(0x161C, tx * 100); wi32(0x161E, ty * 100)
  wr(STEP, 60)
  M7_far_point = true
  local bad = point_to(tx, ty)
  if bad then                                   -- точка не та: ход не выдаём
    wr(0x1618, 2)
    wtext(bad)
    point_to(boot.x, boot.y)
    leave(3, 5)
    return
  end
  wr(0x1618, 1)
  if not set_speed(5) then point_to(boot.x, boot.y); refuse(5); return end
  M7_moving = true
  M7_watch = true
  if stop_seen() then
    M7_watch = false
    M7_moving = false
    point_to(boot.x, boot.y)
    leave(3, 2)
    return
  end
  local t0 = ms()
  wr(STEP, 70)
  M7_in_movl = true
  local ok, err = pcall(function() MovL(PT_NAME) end)
  M7_in_movl = false
  local ticks, mid = M7_movl_ticks, M7_movl_mid -- до любого вызова платформы после MovL
  wr(STEP, 71)
  wi32(0x163A, ms() - t0)
  wr(0x163D, ticks)
  wr(0x163E, mid)
  if not ok then wtext(err) end
  wr(0x1619, ok and 1 or 2)
  local ref, same, c = nil, 0, nil              -- доезд под сторожем и STOP
  local calm = false
  for _ = 1, 120 do
    if stop_seen() then pcall(MotionStop) end
    watch()
    M7_hb = (M7_hb + 1) % 32768
    wr(HB, M7_hb)
    DELAY(0.025)
    c = pose()
    if c and ref and same_place(c, ref, 0.5) then same = same + 1 else ref, same = c, c and 1 or 0 end
    if same >= 10 then calm = true; break end
  end
  watch()
  M7_watch = false
  M7_moving = false
  if c then put_pose(0x1630, c); wr(0x1638, calm and 1 or 2) end
  bad = point_to(boot.x, boot.y)                -- на любом выходе точка снова в старте
  M7_far_point = false
  local ret
  if M7_stopped then
    ret = 2
  elseif not calm then
    ret = 3
  elseif same_place(c, boot, 5) then
    ret = 5
  elseif bad then
    ret = 4
  else
    wr(STEP, 80)
    M7_watch = true
    local r = movl(PT_NAME, 5)
    local _, back_calm = settle()
    watch()
    M7_watch = false
    M7_moving = false
    ret = (r == "ok" and back_calm and not M7_stopped) and 1 or (M7_stopped and 2 or 4)
  end
  leave(3, ret)
end

function f1()
  local ok, err = pcall(function()
    wr(STATE, 1)
    print("x7: жду GO. После GO проба включит серво: пробный ход и MovL в недостижимую точку")
    while rd(GO) ~= 1 do
      stop_seen()
      tick()
    end
    if stop_seen() then refuse(8); return end
    if M7_c2 == 0 then refuse(10); return end
    probe_move()
    print("x7: конец")
  end)
  if not ok then
    pcall(MotionStop)
    if M7_far_point then point_to(boot.x, boot.y) end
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
  if MultiTask == nil or MovL == nil or MotionStop == nil or Override == nil or SetGlobalPoint == nil or WritePoint == nil or ReadPoint == nil or TimerOn == nil or TimerRead == nil then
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
  if boot.x ^ 2 + boot.y ^ 2 < 1000 ^ 2 then refuse(9); return false end
  wr(STEP, 20)
  return true
end

if start() then MultiTask(f1, f2) end
