-- =====================================================================
--  Проба x9 «большие движения». Самостоятельный main.lua. ЕСТЬ ДВИЖЕНИЕ. Только Virtual Robot.
--  Без GO ничего не двигается. Клиент — extra/x9_read.py.
--  СЕРВО: после GO и проверок проба САМА вызывает RobotServoOn() и в конце НЕ выключает.
--  Перед Run в DRAStudio должны быть активны UF 0 и TF 0.
--
--  ПРЕДЕЛЫ ОСЕЙ. Источник: паспорт Delta робота владельца DRS60L6SS2BN005: J1 ±133, J2 ±153,
--  J4 ±360 градусов, ход J3 200 мм. J1_LIM, J2_LIM, J4_LIM = 120, 140, 180 — нарочно уже паспорта.
--  Программные пределы, заданные в DRAStudio, отдельно НЕ читались.
--  При LIMITS_CONFIRMED = false движения нет (отказ 24).
--  Цель за программным пределом даёт на контроллере АВАРИЮ, которую pcall не ловит, поэтому все цели
--  и все отрезки маршрута проверяются по обратной задаче ДО первого движения.
--
--  Две задачи MultiTask: f1 — только движение, по командам ПК; f2 — регистры (STOP, стоп замера).
--  Только MovL. Override только 10 и 30. TimerRead и MovP не используются. ПК координат не передаёт.
--
--  Части (команды ПК): A цикл «W -> над Pi -> вниз -> вверх -> корзина» (10 и 30 %); B цепочка PASS
--  W-P1-P2-P3-BIN (30 %); C смещения MovL(C0 + X()+Y()+Z()+RZ()) (10 %); D смена цели на ходу W->P1,
--  стоп замера, затем MovL(P3) (10 %); E стоп замера на ходу W->P3 (10 и 30 %). Возвраты — 10 %.
--  STOP: регистр 0x1607, любое ненулевое. Защёлкивается, после него команд хода нет.
--
--  Блок 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=9  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP  0x1603 HEARTBEAT f1  0x1604 GO  0x1607 STOP
--    0x1608 REASON (1 поза, 3 точки, 4 нет функции, 5 скорость, 6 рука не там, 8 STOP до GO,
--           12 ошибка f2, 14 серво, 15 RobotHand не 0/1, 20 старт вне зоны, 21 |RZ старта| > 150,
--           22 цель или отрезок вне зоны, 23 предел сустава, 24 пределы не подтверждены)
--    0x1609 STOPPED  0x160A RETURN  0x160B STEP ошибки  0x160C..0x160F поза на старте ×0.1
--    0x1610 поза записана  0x1611 номер цели отказа  0x1612 RobotHand  0x1613 HEARTBEAT f2
--  Номера целей: 0 старт, 1 W, 2/3 P1 верх/низ, 4/5 P2, 6/7 P3, 8 BIN, 9 C0, 10..14 C0 + смещение.
--  Пишет ПК:
--    0x1623 счётчик «стопа замера»  0x1624 команда (1 в W, 2 цикл A, 3 цепочка B, 4 смещения C,
--    5 смена цели D, 6 стоп замера E, 9 конец)  0x1625 номер команды (писать последним)
--    0x1626 номер Pi (1..3)  0x1627 скорость, % (10 или 30)
--  Пишет робот:
--    0x1636 эхо «стопа замера»  0x1638 номер выполненной команды  0x1639 её код (1 ок, 2 ошибка
--    вызова, 3 STOP, 4 поза не успокоилась, 5 рука не там, 6 MotionStop не остановил,
--    7 рука не поехала, 8 отрезок от фактической позы не прошёл проверку)
--    стоп замера 0x1650: увиден(1), X,Y,Z при виде ×0.1, X,Y,Z покоя ×0.1,
--            итог (1 остановлена до цели, 2 стоп пришёл поздно, 0 не приходил), D: дошла до P3(1)
--    смещения 0x1660 + 5*(k-1): ошибка X,Y,Z,RZ ×0.001 со знаком, приход (1 в допуске 0.1, 2 нет)
--    0x16E0..0x16FF текст ошибки
-- =====================================================================

local PROBE = 9
local BASE, ID, STATE, STEP, HB, GO, STOP = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604, 0x1607
local R_REASON, R_STOPPED, R_RETURN, R_ERRSTEP, R_START, R_STARTOK = 0x1608, 0x1609, 0x160A, 0x160B, 0x160C, 0x1610
local R_TARGET, R_HAND, HB2 = 0x1611, 0x1612, 0x1613
local C_HALT, C_KIND, C_SEQ, C_ARG, C_SPD = 0x1623, 0x1624, 0x1625, 0x1626, 0x1627
local HALTACK, DONE, CODE = 0x1636, 0x1638, 0x1639
local R_HALT, R_OFF, ERRTEXT = 0x1650, 0x1660, 0x16E0

-- зона, мм (те же числа в x9_read.py); RZ — стартовый ± RZ_BAND
local X_MIN, X_MAX, Y_MIN, Y_MAX, Z_MIN, Z_MAX = 250, 450, -250, 100, -80, -10
local RZ_BAND, START_RZ_MAX = 20, 150
-- плечо, мм, и пределы осей, градусы: уже паспортных (источник — в шапке)
local L_ARM = 300
local J1_LIM, J2_LIM, J4_LIM = 120, 140, 180
local LIMITS_CONFIRMED = true

local Z_UP, Z_DOWN, Z_BASE = -20, -70, -45
local PT_W, PT_P1, PT_P2, PT_P3, PT_BIN = {300, -100}, {420, -200}, {350, 40}, {280, -220}, {260, 80}
local OFFSETS = {{30, 0, 0, 0}, {0, 30, 0, 0}, {0, 0, -30, 0}, {0, 0, 0, 20}, {20, -20, -20, -15}}
local SPD_SLOW, SPD_FAST = 10, 30                   -- %
local CHECK_STEP = 10                               -- мм между проверяемыми точками отрезка
local ARRIVE, OFF_TOL, HOME_TOL = 0.5, 0.1, 0.05    -- мм и градусы
local SETTLE_MAX = 600

local POSTURE = {0, 0, 0, 0, 0, 0, 0, 4}
local POINT_ID = 90                                 -- глобальные точки 90..99

-- общее состояние задач — глобалы, как в x4
M9_hb, M9_hb2 = 0, 0
M9_stopped, M9_moving = false, false
M9_task_err = nil
M9_haltable, M9_halt_hit, M9_halt_at, M9_halt_last = false, false, nil, 0
M9_lost = false                                     -- возврат в старт не доехал

local boot = nil
local T, NAME = {}, {}                              -- цели по номерам 0..14 и имена точек 0..9
local atan2 = math.atan2 or math.atan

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
local function wtext(s)
  s = tostring(s)
  for i = 0, 31 do
    wr(ERRTEXT + i, (string.byte(s, 2 * i + 1) or 0) * 256 + (string.byte(s, 2 * i + 2) or 0))
  end
end

-- число от геттера или nil
local function get(f)
  local ok, v = pcall(f)
  if ok and type(v) == "number" then return v end
  return nil
end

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

local function distance(a, b)
  return math.sqrt((a.x - b.x) ^ 2 + (a.y - b.y) ^ 2 + (a.z - b.z) ^ 2)
end

-- =====================  ПРОВЕРКИ ДО ДВИЖЕНИЯ  ======================
-- e — допуск: цели проверяются строго, фактическая поза — с допуском прихода (шум геттеров на краю)
local function in_zone(p, e)
  e = e or 0.000001
  return p.x >= X_MIN - e and p.x <= X_MAX + e and p.y >= Y_MIN - e and p.y <= Y_MAX + e
     and p.z >= Z_MIN - e and p.z <= Z_MAX + e and abs(p.r - boot.r) <= RZ_BAND + e
end

-- обратная задача двух равных плеч, ноль J1 по +X. sign — локтевая конфигурация
local function ik(x, y, sign)
  local c = (x * x + y * y - 2 * L_ARM * L_ARM) / (2 * L_ARM * L_ARM)
  if c < -1 or c > 1 then return nil end
  local j2 = sign * math.deg(math.acos(c))
  return math.deg(atan2(y, x)) - j2 / 2, j2
end

-- обе конфигурации обязаны быть в пределах
local function joints_ok(x, y, r)
  for k = 1, 2 do
    local j1, j2 = ik(x, y, k == 1 and 1 or -1)
    if not j1 then return false end
    if abs(j1) > J1_LIM or abs(j2) > J2_LIM or abs(r - j1 - j2) > J4_LIM then return false end
  end
  return true
end

local function point_bad(p, e)
  if not in_zone(p, e) then return 22 end
  if not joints_ok(p.x, p.y, p.r) then return 23 end
  return nil
end

-- точки вдоль прямой не реже CHECK_STEP мм: внутри отрезка угол бывает больше, чем на концах
local function segment_bad(a, b, e)
  local n = math.ceil(distance(a, b) / CHECK_STEP)
  if n < 1 then n = 1 end
  for i = 0, n do
    local t = i / n
    local why = point_bad({x = a.x + (b.x - a.x) * t, y = a.y + (b.y - a.y) * t,
                           z = a.z + (b.z - a.z) * t, r = a.r + (b.r - a.r) * t}, e)
    if why then return why end
  end
  return nil
end

local function build_targets()
  local r = boot.r
  local function at(xy, z) return {x = xy[1], y = xy[2], z = z, r = r} end
  T[0] = {x = boot.x, y = boot.y, z = boot.z, r = r}
  T[1] = at(PT_W, Z_UP)
  T[2], T[3] = at(PT_P1, Z_UP), at(PT_P1, Z_DOWN)
  T[4], T[5] = at(PT_P2, Z_UP), at(PT_P2, Z_DOWN)
  T[6], T[7] = at(PT_P3, Z_UP), at(PT_P3, Z_DOWN)
  T[8] = at(PT_BIN, Z_UP)
  T[9] = at(PT_W, Z_BASE)
  for k = 1, #OFFSETS do
    local o = OFFSETS[k]
    T[9 + k] = {x = T[9].x + o[1], y = T[9].y + o[2], z = T[9].z + o[3], r = r + o[4]}
  end
end

-- все отрезки программы: откуда, куда
local function route()
  local list = {{0, 1}, {1, 0}, {1, 9}, {9, 1}, {2, 4}, {4, 6}, {6, 8}, {2, 1}, {6, 1}, {1, 6}}
  for i = 1, 3 do
    local up, down = 2 * i, 2 * i + 1
    list[#list + 1] = {1, up}
    list[#list + 1] = {up, down}
    list[#list + 1] = {down, up}
    list[#list + 1] = {up, 8}
    list[#list + 1] = {8, 1}
  end
  for k = 1, #OFFSETS do
    list[#list + 1] = {9, 9 + k}
    list[#list + 1] = {9 + k, 9}
  end
  return list
end

-- возврат: nil или код отказа и номер цели
local function check_all()
  for n = 0, 9 + #OFFSETS do
    local why = point_bad(T[n])
    if why then return why, n end
  end
  local list = route()
  for i = 1, #list do
    local why = segment_bad(T[list[i][1]], T[list[i][2]])
    if why then return why, list[i][2] end
  end
  -- D: стоп замера может застать руку где угодно на W -> P1, оттуда ход в P3
  local n = math.ceil(distance(T[1], T[2]) / CHECK_STEP)
  for i = 0, n do
    local t = i / n
    local from = {x = T[1].x + (T[2].x - T[1].x) * t, y = T[1].y + (T[2].y - T[1].y) * t, z = T[1].z, r = T[1].r}
    local why = segment_bad(from, T[6])
    if why then return why, 6 end
  end
  return nil
end

local function start_reason(p)
  if p.hand ~= 0 and p.hand ~= 1 then return 15 end
  if p.x < X_MIN or p.x > X_MAX or p.y < Y_MIN or p.y > Y_MAX or p.z < Z_MIN or p.z > Z_MAX then return 20 end
  if abs(p.r) > START_RZ_MAX then return 21 end
  return nil
end

local function verify_point(name, want)
  local keys = {"X", "Y", "Z", "RZ"}
  local values = {want.x, want.y, want.z, want.r}
  for i = 1, #keys do
    local ok, v = pcall(ReadPoint, name, keys[i])
    if not ok or type(v) ~= "number" then return "ReadPoint(" .. keys[i] .. ") не читается" end
    if abs(v - values[i]) > 0.05 then
      return name .. " " .. keys[i] .. "=" .. tostring(v) .. ", ожидалось " .. tostring(values[i])
    end
  end
  return nil
end

-- =====================  СТОП, ОЖИДАНИЕ  ============================
-- STOP защёлкивается. Не прочитался регистр — тоже стоп: иначе его нельзя было бы выполнить.
local function stop_seen()
  if M9_stopped then return true end
  local v = rd(STOP)
  if v == nil or v ~= 0 then
    M9_stopped = true
    wr(R_STOPPED, 1)
  end
  return M9_stopped
end

local function beat()
  M9_hb = (M9_hb + 1) % 32768
  wr(HB, M9_hb)
end

local function tick()
  beat()
  DELAY(0.01)
end

-- 10 чтений подряд в пределах 0.05 мм. STOP выполняется и здесь.
local function settle()
  local ref, same, c = nil, 0, nil
  for _ = 1, SETTLE_MAX do
    if stop_seen() then pcall(MotionStop) end
    beat()
    DELAY(0.025)
    c = axes()
    if c and ref and same_place(c, ref, 0.05) then
      same = same + 1
    else
      ref, same = c, c and 1 or 0
    end
    if same >= 10 then break end
  end
  return c, same >= 10
end

local function set_speed(spd)
  if spd ~= SPD_SLOW and spd ~= SPD_FAST then return false end
  return (pcall(Override, spd))
end

local function refuse(reason, target, text)
  wr(R_REASON, reason)
  wr(R_TARGET, target or 0)
  if text then wtext(text) end
  wr(STATE, 4)
  print("x9: ОТКАЗ " .. reason .. " цель " .. tostring(target or 0) .. " " .. tostring(text or ""))
end

-- =====================  f2: РЕГИСТРЫ  ==============================
-- «стоп замера»: только пока идёт замеряемый ход. Не защёлкивается и не заменяет STOP.
local function halt_now(number)
  if M9_haltable and not M9_halt_hit then
    M9_halt_hit = true
    pcall(MotionStop)                               -- сначала стоп, потом чтение позы
    M9_halt_at = axes()
  end
  wr(HALTACK, number)
end

local function com_step()
  M9_hb2 = (M9_hb2 + 1) % 32768
  wr(HB2, M9_hb2)
  if stop_seen() and M9_moving then pcall(MotionStop) end
  local halt = rd(C_HALT)
  if halt and halt ~= M9_halt_last then
    M9_halt_last = halt
    if halt ~= 0 then halt_now(halt) end
  end
end

function f2()
  local ok, err = pcall(com_step)
  if not ok then
    M9_task_err = tostring(err)
    M9_stopped = true
    wr(R_STOPPED, 3)
    pcall(MotionStop)
  end
end

-- =====================  ХОДЫ f1  ===================================
-- Коды: 1 ок, 2 ошибка вызова, 3 STOP, 4 не успокоилась, 5 рука не там, 7 не поехала, 8 отрезок
-- поза, если рука там, где ждём (1 мм и 1° от номинала), иначе nil. Эти допуски не номинал, поэтому
-- первый отрезок хода проверяется из этой же фактической позы
local function at(n)
  local c = pose()
  if c and c.hand == boot.hand and same_place(c, T[n], 1) then return c end
  return nil
end

-- общий конец хода: покой и разбор. Возврат: код, поза покоя
local function after_move(ok, err)
  if not ok then pcall(MotionStop) end
  local c, calm = settle()
  M9_moving, M9_haltable = false, false
  if not ok then wtext(err); return 2, c end
  if M9_stopped then return 3, c end
  if not calm then return 4, c end
  return 1, c
end

local function arrival(c, goal, from, tol)
  if same_place(c, goal, tol) then return 1 end
  if same_place(c, from, 0.5) then return 7 end
  return 5
end

-- один ход из покоя в цель n. Отрезок проверяется от фактической позы: после стопа она любая.
local function go_to(n, spd, tol)
  local from = pose()
  if not from then return 5 end
  if same_place(from, T[n], tol) then return 1 end
  if segment_bad(from, T[n], ARRIVE) then return 8 end
  if not set_speed(spd) then return 2 end
  M9_moving = true
  local ok, err = true, nil
  if not stop_seen() then                           -- последняя проверка прямо перед командой
    ok, err = pcall(function() MovL(NAME[n]) end)
  end
  local code, c = after_move(ok, err)
  if code ~= 1 then return code end
  return arrival(c, T[n], from, tol)
end

-- маршрут из нескольких отрезков без ожидания между ними; pass — PASS на всех, кроме последнего
local function run_path(list, spd, pass)
  if not set_speed(spd) then return 2 end
  local from = at(list[1])
  if not from then return 5 end
  if segment_bad(from, T[list[2]], ARRIVE) then return 8 end
  M9_moving = true
  local ok, err = pcall(function()
    for i = 2, #list do
      beat()
      if stop_seen() then return end                -- после стопа отрезки не выдаются
      if pass and i < #list then MovL(NAME[list[i]], PASS()) else MovL(NAME[list[i]]) end
    end
  end)
  local code, c = after_move(ok, err)
  if code ~= 1 then return code end
  return arrival(c, T[list[#list]], T[list[1]], ARRIVE)
end

local function run_cycle()
  local i, spd = rd(C_ARG), rd(C_SPD)
  if i ~= 1 and i ~= 2 and i ~= 3 then return 2 end
  local up, down = 2 * i, 2 * i + 1
  return run_path({1, up, down, up, 8}, spd, false)
end

local function run_chain()
  local ok, err = pcall(function()
    PassMode("DISTANT", "PLON")
    SetOverlapDistance(5)
  end)
  if not ok then wtext(err); return 2 end
  return run_path({1, 2, 4, 6, 8}, SPD_FAST, true)
end

local function clamp(v)
  if v > 32767 then return 32767 end
  if v < -32767 then return -32767 end
  return v
end

local function offset_move(k)
  local o, want, row = OFFSETS[k], T[9 + k], R_OFF + 5 * (k - 1)
  local built, target = pcall(function()
    return NAME[9] + X(o[1]) + Y(o[2]) + Z(o[3]) + RZ(o[4])
  end)
  if not built then wtext(target); return 2 end
  if not set_speed(SPD_SLOW) then return 2 end
  local from = at(9)
  if not from then return 5 end
  if segment_bad(from, want, ARRIVE) then return 8 end
  M9_moving = true
  local ok, err = true, nil
  if not stop_seen() then
    ok, err = pcall(function() MovL(target) end)
  end
  local code, c = after_move(ok, err)
  if code ~= 1 then return code end
  local dx, dy, dz, dr = c.x - want.x, c.y - want.y, c.z - want.z, c.r - want.r
  wr(row, clamp(dx * 1000)); wr(row + 1, clamp(dy * 1000))
  wr(row + 2, clamp(dz * 1000)); wr(row + 3, clamp(dr * 1000))
  local good = abs(dx) <= OFF_TOL and abs(dy) <= OFF_TOL and abs(dz) <= OFF_TOL and abs(dr) <= OFF_TOL
  wr(row + 4, good and 1 or 2)                      -- расхождение идёт в отчёт, прогон не рвётся
  if same_place(c, T[9], 0.5) then return 7 end
  if not in_zone(c, ARRIVE) then return 8 end
  return 1
end

local function run_offsets()
  for a = R_OFF, R_OFF + 5 * #OFFSETS - 1 do wr(a, 0) end
  if not at(1) then return 5 end
  local code = go_to(9, SPD_SLOW, ARRIVE)
  for k = 1, #OFFSETS do
    if code ~= 1 then return code end
    code = offset_move(k)
    if code ~= 1 then return code end
    code = go_to(9, SPD_SLOW, ARRIVE)               -- назад в C0 из фактической позы
  end
  if code ~= 1 then return code end
  return go_to(1, SPD_SLOW, ARRIVE)
end

-- замеряемый ход W -> goal со «стопом замера»; retarget — после остановки ехать в другую цель
local function run_halted(goal, spd, retarget)
  for a = R_HALT, R_HALT + 8 do wr(a, 0) end
  if not set_speed(spd) then return 2 end
  local from = at(1)
  if not from then return 5 end
  if segment_bad(from, T[goal], ARRIVE) then return 8 end
  M9_halt_hit, M9_halt_at = false, nil
  M9_moving, M9_haltable = true, true
  local ok, err = pcall(function()
    if stop_seen() or M9_halt_hit then return end
    MovL(NAME[goal])
  end)
  local code, c = after_move(ok, err)
  local seen = M9_halt_hit and M9_halt_at or nil
  if seen then
    wr(R_HALT, 1)
    wr(R_HALT + 1, seen.x * 10); wr(R_HALT + 2, seen.y * 10); wr(R_HALT + 3, seen.z * 10)
  end
  if c then
    wr(R_HALT + 4, c.x * 10); wr(R_HALT + 5, c.y * 10); wr(R_HALT + 6, c.z * 10)
  end
  if code ~= 1 then return code end
  if same_place(c, T[goal], ARRIVE) then
    -- дошла до цели: стоп пришёл поздно или не приходил; но увиден далеко от цели — не остановил
    if seen and distance(seen, T[goal]) >= 5 then return 6 end
    if M9_halt_hit then wr(R_HALT + 7, 2) end
    return go_to(1, SPD_SLOW, ARRIVE)
  end
  if same_place(c, T[1], 0.5) then return 7 end
  if not M9_halt_hit then return 5 end
  wr(R_HALT + 7, 1)
  if retarget then
    code = go_to(retarget, SPD_SLOW, ARRIVE)        -- после покоя, проверки отрезка и STOP
    if code ~= 1 then return code end
    wr(R_HALT + 8, 1)
  end
  return go_to(1, SPD_SLOW, ARRIVE)
end

local function run_to_w()
  return go_to(1, SPD_SLOW, ARRIVE)
end

local function run_retarget()
  return run_halted(2, SPD_SLOW, 6)
end

local function run_stop_measure()
  local spd = rd(C_SPD)
  if spd ~= SPD_SLOW and spd ~= SPD_FAST then return 2 end
  return run_halted(6, spd, nil)
end

local RUN = {run_to_w, run_cycle, run_chain, run_offsets, run_retarget, run_stop_measure}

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
    wr(STEP, 40 + (kind or 0))
    local code = RUN[kind] and RUN[kind]() or 2
    wr(CODE, code)
    wr(DONE, seq)                                   -- номер ПОСЛЕ результатов
    if code == 3 then return "stop" end
    if code == 4 then return "unsettled" end
    if code ~= 1 then return "err" end
  end
end

-- возврат в старт: только без стопа, без ошибки, из покоя и из позы в зоне; засчитан только по позе
local function finish(res)
  local ret
  if M9_stopped then
    ret = 2
  elseif res == "unsettled" then
    ret = 3
  elseif res ~= "ok" then
    ret = 6
  else
    wr(STEP, 90)
    local c = pose()
    if c and same_place(c, T[0], HOME_TOL) then
      ret = 5
    else
      local code = go_to(0, SPD_SLOW, HOME_TOL)
      if code == 1 then ret = 1 elseif M9_stopped then ret = 2 else ret = 4; M9_lost = true end
    end
  end
  wr(R_RETURN, ret)
  pcall(Override, SPD_SLOW)                         -- серво остаётся включённым: скорость низкая
end

local function idle_forever()
  while true do tick() end
end

function f1()
  local ok, err = pcall(function()
    wr(STATE, 1)
    print("x9: жду GO. После GO проба включит серво, робот поедет по всей зоне")
    while rd(GO) ~= 1 and not M9_task_err do
      stop_seen()
      tick()
    end
    if M9_task_err then refuse(12, 0, M9_task_err); return end
    if stop_seen() then refuse(8); return end
    wr(STEP, 25)
    local now = pose()
    if not now then refuse(1); return end
    local why = start_reason(now)                   -- по фактической позе перед первым движением
    if why then refuse(why); return end
    if now.hand ~= boot.hand or not same_place(now, boot, 1) then refuse(6); return end
    local on, problem = pcall(function() RobotServoOn() end)
    if not on then refuse(14, 0, problem); return end
    local last = rd(C_SEQ) or 0                     -- до STATE=2: после него ПК уже шлёт команды
    wr(STATE, 2)
    local res = command_loop(last)
    finish(res)
    if M9_task_err then wr(R_REASON, 12); wtext(M9_task_err) end
    if M9_task_err or M9_lost or ((res == "err" or res == "unsettled") and not M9_stopped) then
      wr(R_ERRSTEP, rd(STEP) or 0)
      wr(STATE, 5)
    else
      wr(STEP, 99)
      wr(STATE, 3)
    end
    print("x9: конец")
  end)
  if not ok then
    M9_moving = false
    pcall(MotionStop)
    pcall(Override, SPD_SLOW)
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
  if MultiTask == nil or MovL == nil or MotionStop == nil or Override == nil or PASS == nil
     or PassMode == nil or SetOverlapDistance == nil or SetGlobalPoint == nil or WritePoint == nil
     or ReadPoint == nil or RobotServoOn == nil or X == nil or Y == nil or Z == nil or RZ == nil
     or math.acos == nil or math.deg == nil or math.sqrt == nil or math.ceil == nil or atan2 == nil
     or abs(math.deg(atan2(1, -1)) - 135) > 0.001 then
    refuse(4)
    return false
  end
  wr(STEP, 2)
  boot = pose()
  if not boot then refuse(1); return false end
  wr(R_START, boot.x * 10); wr(R_START + 1, boot.y * 10); wr(R_START + 2, boot.z * 10); wr(R_START + 3, boot.r * 10)
  wr(R_HAND, boot.hand or -1)
  wr(R_STARTOK, 1)
  local why = start_reason(boot)
  if why then refuse(why); return false end
  wr(STEP, 3)
  build_targets()
  local bad, target = check_all()                   -- все цели и отрезки до всякого движения
  if bad then refuse(bad, target); return false end
  if not LIMITS_CONFIRMED then refuse(24); return false end
  wr(STEP, 10)
  if not (pcall(SpdL, 500) and pcall(AccL, 5000) and pcall(DecL, 5000)) then refuse(5); return false end
  pcall(SpdJ, 30); pcall(AccJ, 50); pcall(DecJ, 50)
  wr(STEP, 11)
  for n = 0, 9 do                                   -- точки с рукой старта, читаются обратно
    NAME[n] = "GL_X9_" .. n
    local p = T[n]
    local ok, err = pcall(function()
      SetGlobalPoint(POINT_ID + n, NAME[n], p.x, p.y, p.z, p.r, boot.hand, 0, 0, POSTURE)
    end)
    local wrong = not ok and tostring(err) or verify_point(NAME[n], p)
    if wrong then refuse(3, n, wrong); return false end
  end
  wr(STEP, 20)
  return true
end

if start() then MultiTask(f1, f2) end
