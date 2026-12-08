-- =====================================================================
--  Проба x2: тики f2/f3 в простое (S2) и ошибка в задаче без pcall (S16).
--  Самостоятельный main.lua. Движения НЕТ. Ошибка бросается только после GO, один раз.
--
--  Блок результата 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=2  0x1601 STATE (0 идёт окно простоя, 1 ждёт GO, 2 идёт, 3 готово,
--    4 отказ: нет MultiTask)  0x1602 STEP  0x1603 HEARTBEAT (растит f1)  0x1604 GO
--    0x1608, 0x160A, 0x160C  i32 живые счётчики f1, f2, f3
--    0x160E i32 длина окна простоя, мс (-1 нет таймера)
--    0x1610, 0x1612, 0x1614  i32 тики f1, f2, f3 за окно простоя
--    0x1616 ошибка брошена (1)   0x1617 чем: 1 error(), 2 обращение к полю nil
--    0x1618, 0x161A, 0x161C  i32 счётчики f1, f2, f3 в момент ошибки
--    0x161E, 0x1620, 0x1622  i32 прирост f1, f2, f3 после ошибки (окно 200 тиков f1)
--    0x1624 i32 длина окна после ошибки, мс
--    0x1626 итог: 1 ошибка брошена, f1 дожила до конца окна; 2 f2 после GO не вызвалась
--    0x1627 что f2 видит в local, которую f1 поменяла на 123 (5 — старое значение)
--  Если ошибка остановила весь проект: STATE=2, STEP=20, HEARTBEAT замер — это и ответ.
--  MultiTask НЕ обёрнут в pcall нарочно: иначе ошибка задачи была бы перехвачена.
-- =====================================================================

local PROBE = 2
local BASE, ID, STATE, STEP, HB, GO = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604
local WINDOW, TICK = 200, 0.01

X2_c1, X2_c2, X2_c3 = 0, 0, 0
X2_at1, X2_at2, X2_at3 = 0, 0, 0
X2_go, X2_raised = false, false
local shared_local = 5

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

-- наличие проверяется сравнением с nil: каким type() отвечают встроенные функции, не доказано
local has_timer = TimerOn ~= nil and TimerRead ~= nil
local function timer_start() if has_timer then pcall(TimerOn) end end
local function timer_ms()
  if not has_timer then return -1 end
  local ok, v = pcall(TimerRead)
  if ok and type(v) == "number" then return v end
  return -1
end

local function tick()                          -- один тик f1
  X2_c1 = X2_c1 + 1
  wi32(0x1608, X2_c1)
  wr(HB, X2_c1 % 32768)
  DELAY(TICK)
end

-- f1: ведущая задача. Только здесь есть циклы и DELAY.
function f1()
  shared_local = 123
  timer_start()
  local from1, from2, from3 = X2_c1, X2_c2, X2_c3
  for _ = 1, WINDOW do tick() end
  wi32(0x160E, timer_ms())
  wi32(0x1610, X2_c1 - from1)
  wi32(0x1612, X2_c2 - from2)
  wi32(0x1614, X2_c3 - from3)
  print("x2 простой: тики f1/f2/f3 = " .. (X2_c1 - from1) .. "/" .. (X2_c2 - from2) .. "/" .. (X2_c3 - from3))
  wr(STATE, 1)
  print("x2: жду GO (движения нет)")
  while rd(GO) ~= 1 do tick() end
  wr(STATE, 2)
  X2_go = true
  for _ = 1, WINDOW do                         -- ждём, пока f2 получит тик и бросит ошибку
    tick()
    if X2_raised then break end
  end
  if X2_raised then
    local base1, base2, base3 = X2_at1, X2_at2, X2_at3
    timer_start()
    for _ = 1, WINDOW do
      tick()
      wi32(0x161E, X2_c1 - base1)
      wi32(0x1620, X2_c2 - base2)
      wi32(0x1622, X2_c3 - base3)
      wi32(0x1624, timer_ms())
    end
    wr(0x1626, 1)
    print("x2 после ошибки: прирост f1/f2/f3 = " .. (X2_c1 - base1) .. "/" .. (X2_c2 - base2) .. "/" .. (X2_c3 - base3))
  else
    wr(0x1626, 2)
    print("x2: f2 после GO ни разу не вызвалась, ошибка не брошена")
  end
  wr(STEP, 30)
  wr(STATE, 3)
  print("x2: готово")
  while true do tick() end
end

-- f2: без while и DELAY. Один раз после GO бросает ошибку БЕЗ pcall.
function f2()
  X2_c2 = X2_c2 + 1
  wi32(0x160A, X2_c2)
  wr(0x1627, shared_local)
  if X2_go and not X2_raised then
    X2_raised = true
    X2_at1, X2_at2, X2_at3 = X2_c1, X2_c2, X2_c3
    wi32(0x1618, X2_at1)
    wi32(0x161A, X2_at2)
    wi32(0x161C, X2_at3)
    wr(0x1616, 1)
    local kind = (error ~= nil) and 1 or 2
    wr(0x1617, kind)
    print("x2: намеренная ошибка в f2")
    wr(STEP, 20)
    if kind == 1 then error("x2: намеренная ошибка в f2") end
    local nothing = nil
    nothing.field = 1
  end
end

function f3()
  X2_c3 = X2_c3 + 1
  wi32(0x160C, X2_c3)
end

-- ── старт ──
for a = BASE, BASE + 0xFF do wr(a, 0) end
wr(ID, PROBE)
if MultiTask == nil then
  wr(STATE, 4)
  print("x2: нет MultiTask — проба невозможна")
else
  wr(STEP, 1)
  MultiTask(f1, f2, f3)
end
