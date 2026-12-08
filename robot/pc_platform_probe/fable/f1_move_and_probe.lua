-- f1go: перед пробой f1 выводит руку в вытянутое положение (J2 = 0, затем J1 = 0).
--
-- !!! ЭТА ЧАСТЬ ДВИГАЕТ РУКУ. ТОЛЬКО Virtual Robot. В настоящий робот НЕ загружать:
-- !!! программа не отличает симулятор от контроллера.
--
-- MovJ на VRC раньше не исполнялся. Аргумент 0 выбран безопасным при любом смысле команды:
-- если это абсолютный угол, ось поворачивается к нулю; если относительный, рука не сдвинется
-- и блок напишет «не дошла».
do
  local SPEED = 10                  -- Override, %
  local J1_LIM, J2_LIM = 120, 140   -- старт вне этих пределов: отказ без движения (как в x9)
  local TOL = 0.05                  -- градусы
  local WAIT_STEPS = 300            -- по 0.05 с, не меньше 15 с на ось

  local function say(text) print("f1go: " .. tostring(text)) end

  local function angle(f)
    local ok, v = pcall(f)
    if ok and type(v) == "number" then return v end
    return nil
  end

  local function to_zero(axis, getter)
    say("MovJ(" .. axis .. ", 0)")
    local ok, err = pcall(MovJ, axis, 0)
    if not ok then
      say("MovJ отказ: " .. tostring(err))
      return false
    end
    for _ = 1, WAIT_STEPS do
      local v = angle(getter)
      if v ~= nil and math.abs(v) <= TOL then return true end
      DELAY(0.05)
    end
    say("J" .. axis .. " не дошла до 0, сейчас " .. tostring(angle(getter)))
    return false
  end

  local j1, j2 = angle(RobotJ1), angle(RobotJ2)
  say("старт: J1=" .. tostring(j1) .. " J2=" .. tostring(j2))
  if j1 == nil or j2 == nil then
    say("суставы не читаются: движения нет")
  elseif math.abs(j1) > J1_LIM or math.abs(j2) > J2_LIM then
    say("старт вне пределов: движения нет")
  elseif math.abs(j1) <= TOL and math.abs(j2) <= TOL then
    say("рука уже вытянута: движения нет")
  else
    local ok, err = pcall(function()
      RobotServoOn()
      Override(SPEED)
    end)
    if not ok then
      say("серво или скорость не включились, движения нет: " .. tostring(err))
    else
      DELAY(0.5)
      if to_zero(2, RobotJ2) and to_zero(1, RobotJ1) then
        DELAY(0.5)
        say("рука вытянута")
      end
    end
  end
  say("итог: J1=" .. tostring(angle(RobotJ1)) .. " J2=" .. tostring(angle(RobotJ2)))
end

-- f1: может ли программа робота читать позу из системных регистров, и переживает ли
-- объявление точки вытянутую руку. БЕЗ ДВИЖЕНИЯ: серво не включается, команд хода нет, выходы
-- не трогаются. Сервер на ПК не нужен.
--
-- Как запускать: весь файл вставить в main.lua, нажать Run, дождаться "f1: конец" (несколько
-- секунд). Итоги — в консоли и в регистрах 0x1780..0x17BF (читает f1_read.py, только FC3).
-- Запустить дважды: рука согнута (J2 не 0) и рука вытянута (X = 600, Y = 0).
-- Каждый прогон получает номер (регистр BASE + 32), он отличается от номера прошлого прогона.
--
-- Вопросы (подробно — README.md рядом):
--   Q1  читает ли ReadModbus / MultiReadModbus системные адреса 0x00F0 (поза) и 0x0168 (суставы);
--   Q2  равны ли они RobotX/Y/Z/RZ в покое;
--   Q3  цена: серия чтений регистров против серии геттеров (таймер только до и после серии);
--   Q4  принимает ли SetGlobalPoint точку с ЗАДАННОЙ рукой (0 и 1), когда рука вытянута;
--   Q5  какие функции из списка есть в этой версии.
--
-- Пишет: только 0x1780..0x17BF и две глобальные точки 88, 89 ("GL_F1A", "GL_F1B").
-- Форма вызовов взята из проб, уже исполнявшихся на VRC (extra/x9_cycle.lua, extra/y4_cost.lua).

local BASE = 0x1780                 -- блок итогов, 64 слова
local SYS_POSE = 0x00F0             -- X, Y, Z, (RX), (RY), RZ: DW, младшее слово первым, 0.001
local SYS_JOINT = 0x0168            -- J1, J2, J3, J4: DW, 0.001
local ARM_L = 300                   -- плечи 300 + 300 мм (VRC, проба y5/x9)
-- длины серий Q3. На VRC 1000 MultiReadModbus = 15-32 мс при шаге таймера 15.6 мс, поэтому
-- серия регистров длинная. Но сначала пробные N_PILOT чтений: если они дольше PILOT_MS, берётся
-- N_SLOW. 50000 не влезает в слово со знаком: в регистр идёт n / 1000 (оба n кратны 1000).
local N_SYS, N_SLOW, N_GET = 50000, 1000, 100
local N_PILOT, PILOT_MS = 100, 100
-- Y, Z, RZ точки-якоря: внутри зоны, рука согнута. X считается в Q4 (400..409 или 420..429).
local ANCHOR_Y, ANCHOR_Z, ANCHOR_RZ = 0, -20, 0
local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}

local R = {                         -- смещения в блоке итогов
  ID = 0, STATE = 1, STEP = 2, Q1 = 3,
  SYS = 4,                          -- +0..3: X, Y, Z, RZ из системных регистров, x0.1
  GET = 8,                          -- +0..3: то же из геттеров, x0.1
  DIFF = 12,                        -- +0..3: системный минус геттер, x0.001, обрезано до +-32767
  JOK = 16, JNT = 17,               -- суставы: флаг и J1..J4, x0.1
  FK = 21,                          -- |прямая задача по J1, J2 - (X, Y)|, x0.001
  NSYS = 22, MSSYS = 23, NGET = 24, MSGET = 25,
  HAND = 26, ANC0 = 27, ANC1 = 28,
  RDBACK = 29,                      -- биты: 1 точка 88 прочитана обратно как записана, 2 то же 89
  API = 30, POSE_OK = 31,
  RUN = 32,                         -- номер прогона, 1..30000
  ANCX0 = 33, ANCX1 = 34,           -- X, записанный этим прогоном в точки 88 и 89
}

local function say(text) print("f1: " .. tostring(text)) end

local function clamp16(v)
  v = math.floor((v or 0) + 0.5)
  if v > 32767 then return 32767 end
  if v < -32767 then return -32767 end
  return v
end

local function put(off, v) pcall(WriteModbus, BASE + off, "W", clamp16(v)) end

local function get(f)
  if f == nil then return nil end
  local ok, v = pcall(f)
  if ok and type(v) == "number" then return v end
  return nil
end

-- два слова "W" (со знаком, как отдаёт ReadModbus) -> число DW со знаком
local function dw(lo, hi)
  local v = (hi % 65536) * 65536 + (lo % 65536)
  if v >= 2147483648 then v = v - 4294967296 end
  return v
end

-- блок из n слов одним вызовом; nil, если вызов упал или вернул не таблицу нужной длины
local function block(addr, n)
  local ok, t = pcall(MultiReadModbus, addr, n, "W")
  if not ok or type(t) ~= "table" then return nil end
  for i = 1, n do
    if type(t[i]) ~= "number" then return nil end
  end
  return t
end

local function step(n) put(R.STEP, n) end

-- ── начало ──────────────────────────────────────────────────────────────────────────────────
local ok_old, old_run = pcall(ReadModbus, BASE + R.RUN, "W")   -- до обнуления блока
local run = 1
if ok_old and type(old_run) == "number" then run = math.floor(old_run) % 30000 + 1 end
for i = 0, 63 do pcall(WriteModbus, BASE + i, "W", 0) end
put(R.RUN, run)
put(R.ID, 241)
put(R.STATE, 1)
pcall(TimerOn)
say("start")
say("прогон №" .. run)

-- Q2, геттеры: поза в покое
step(10)
local gx, gy, gz, gr = get(RobotX), get(RobotY), get(RobotZ), get(RobotRZ)
local have_pose = gx ~= nil and gy ~= nil and gz ~= nil and gr ~= nil
put(R.POSE_OK, have_pose and 1 or 0)
if have_pose then
  put(R.GET, gx * 10); put(R.GET + 1, gy * 10); put(R.GET + 2, gz * 10); put(R.GET + 3, gr * 10)
  say(string.format("геттеры: X=%.3f Y=%.3f Z=%.3f RZ=%.3f", gx, gy, gz, gr))
else
  say("геттеры позу не отдали")
end
local hand = get(RobotHand)
put(R.HAND, hand or -2)
if have_pose then
  say(string.format("прогон №%d: поза X=%.3f Y=%.3f Z=%.3f RZ=%.3f, RobotHand=%s", run, gx, gy, gz, gr, tostring(hand)))
else
  say("прогон №" .. run .. ": поза не получена, RobotHand=" .. tostring(hand))
end

-- Q1: три способа прочитать системный адрес
step(20)
local q1 = 0
local sys = block(SYS_POSE, 12)
-- блок из одних нулей не считается прочитанным: так же выглядит неподключённая область
local all_zero = sys ~= nil
if sys then
  for i = 1, 12 do
    if sys[i] ~= 0 then all_zero = false end
  end
end
if all_zero then sys = nil end
if sys then q1 = q1 + 1 end
local ok_dw, x_dw = pcall(ReadModbus, SYS_POSE, "DW")
if ok_dw and type(x_dw) == "number" then q1 = q1 + 2 end
local ok_w, x_w = pcall(ReadModbus, SYS_POSE, "W")
if ok_w and type(x_w) == "number" then q1 = q1 + 4 end
if all_zero then q1 = 8 end
put(R.Q1, q1)
say("Q1 флаги (1 блок W, 2 одно DW, 4 одно W, 8 одни нули) = " .. q1)

-- Q2: сравнение с геттерами
step(30)
if sys then
  local sx, sy, sz = dw(sys[1], sys[2]) / 1000, dw(sys[3], sys[4]) / 1000, dw(sys[5], sys[6]) / 1000
  local sr = dw(sys[11], sys[12]) / 1000
  put(R.SYS, sx * 10); put(R.SYS + 1, sy * 10); put(R.SYS + 2, sz * 10); put(R.SYS + 3, sr * 10)
  say(string.format("системные: X=%.3f Y=%.3f Z=%.3f RZ=%.3f", sx, sy, sz, sr))
  if have_pose then
    put(R.DIFF, (sx - gx) * 1000); put(R.DIFF + 1, (sy - gy) * 1000)
    put(R.DIFF + 2, (sz - gz) * 1000); put(R.DIFF + 3, (sr - gr) * 1000)
  end
  local jnt = block(SYS_JOINT, 8)
  if jnt then
    put(R.JOK, 1)
    local j1, j2 = dw(jnt[1], jnt[2]) / 1000, dw(jnt[3], jnt[4]) / 1000
    local j3, j4 = dw(jnt[5], jnt[6]) / 1000, dw(jnt[7], jnt[8]) / 1000
    put(R.JNT, j1 * 10); put(R.JNT + 1, j2 * 10); put(R.JNT + 2, j3 * 10); put(R.JNT + 3, j4 * 10)
    local a1, a12 = math.rad(j1), math.rad(j1 + j2)
    local fx = ARM_L * math.cos(a1) + ARM_L * math.cos(a12)
    local fy = ARM_L * math.sin(a1) + ARM_L * math.sin(a12)
    local ex, ey = fx - sx, fy - sy
    put(R.FK, math.sqrt(ex * ex + ey * ey) * 1000)
    say(string.format("суставы: J1=%.3f J2=%.3f J3=%.3f J4=%.3f", j1, j2, j3, j4))
  else
    say("суставы из системных регистров не прочитаны")
  end
else
  say("системные регистры блоком не прочитаны")
end

-- Q3: цена. Таймер читается только до и после серии (на VRC один TimerRead около 16 мс).
step(40)
if sys then
  local function series(n)
    local t0 = get(TimerRead)
    for _ = 1, n do pcall(MultiReadModbus, SYS_POSE, 12, "W") end
    local t1 = get(TimerRead)
    if t0 and t1 then return t1 - t0 end
    return nil
  end
  local pilot = series(N_PILOT)
  local n = N_SYS
  if pilot == nil or pilot > PILOT_MS then n = N_SLOW end
  say("серия началась: чтений регистров " .. n)
  local ms = series(n)
  if ms then
    put(R.NSYS, n / 1000); put(R.MSSYS, ms)
    say(string.format("серия регистров: n=%d, всего %d мс", n, math.floor(ms)))
    if ms >= 32767 then say("серия регистров: в регистре насыщение на 32767 мс") end
  end
end
if have_pose then
  local t0 = get(TimerRead)
  for _ = 1, N_GET do
    pcall(RobotX); pcall(RobotY); pcall(RobotZ); pcall(RobotRZ)
  end
  local t1 = get(TimerRead)
  if t0 and t1 then
    put(R.NGET, N_GET); put(R.MSGET, t1 - t0)
    say(string.format("серия геттеров (по 4): n=%d, всего %d мс", N_GET, math.floor(t1 - t0)))
    if t1 - t0 >= 32767 then say("серия геттеров: в регистре насыщение на 32767 мс") end
  end
end

-- Q5: какие функции есть (только type(), ничего не вызывается)
step(60)
local API = {
  "registerErrorHandleFile", "MArchL", "MArchP", "MovLR", "OpenWorkSpace", "WorkSpace",
  "SafetyStatus", "GetUF", "ConnectMBC", "SocketServer", "AuxTasksAdd", "ContinueCartesianJOG",
}
local globals = type(_G) == "table" and _G or {}
local mask, bit = 0, 1
for i = 1, #API do
  local present = type(globals[API[i]]) == "function"
  if present then mask = mask + bit end
  say("есть " .. API[i] .. ": " .. tostring(present))
  bit = bit * 2
end
put(R.API, mask)

-- Q4: точка-якорь с заданной рукой, от текущей позы не зависит. Стоит ПОСЛЕДНИМ: если контроллер
-- ответит тревогой, остальные ответы уже в регистрах.
-- Точки 88 и 89 переживают прогон, поэтому X зависит от номера прогона: молча не записанная точка
-- не прочитается обратно как «принята». До объявления точка НЕ читается: как контроллер отвечает на
-- чтение необъявленной точки, неизвестно.
step(70)
say("RobotHand = " .. tostring(hand))
local function anchor(id, name, h, off_x)
  local x = (hand == -1 and 420 or 400) + run % 10
  put(off_x, x)
  local ok, err = pcall(SetGlobalPoint, id, name, x, ANCHOR_Y, ANCHOR_Z, ANCHOR_RZ, h, 0, 0, POSTURE)
  if not ok then
    say("SetGlobalPoint рука " .. h .. " отказ: " .. tostring(err))
    say("точка " .. id .. ": записывал X=" .. x .. ", вызов отказал, обратно не читаю")
    return false, false
  end
  local want = {x, ANCHOR_Y, ANCHOR_Z, ANCHOR_RZ}
  local keys = {"X", "Y", "Z", "RZ"}
  local same, got_x = true, nil
  for i = 1, #keys do
    local read_ok, v = pcall(ReadPoint, name, keys[i])
    if not read_ok or type(v) ~= "number" then v = nil end
    if i == 1 then got_x = v end
    if v == nil or math.abs(v - want[i]) > 0.05 then same = false end
  end
  say("точка " .. id .. ": записывал X=" .. x .. ", прочитано X=" .. tostring(got_x) ..
      ", обратное чтение совпало: " .. tostring(same))
  return true, same
end
local a0, c0 = anchor(88, "GL_F1A", 0, R.ANCX0)
local a1, c1 = anchor(89, "GL_F1B", 1, R.ANCX1)
put(R.ANC0, a0 and 1 or 0)
put(R.ANC1, a1 and 1 or 0)
put(R.RDBACK, (c0 and 1 or 0) + (c1 and 2 or 0))
say("якорь: вызов с рукой 0 " .. tostring(a0) .. ", с рукой 1 " .. tostring(a1))
if hand ~= -1 then say("Q4 этим прогоном не отвечен: рука не вытянута (RobotHand не -1)") end

step(99)
put(R.STATE, 3)
say("конец")
