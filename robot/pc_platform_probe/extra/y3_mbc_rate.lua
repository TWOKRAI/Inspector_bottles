-- y3: скорость и поведение ReadMBC / WriteMBC на Virtual Robot. Без движения: серво не включается,
-- команд хода нет.
-- Перед запуском на ПК должен слушать y3_server.py (127.0.0.1:5031).
-- Весь файл вставить в main.lua и нажать Run. Идёт от 20 с до пары минут; дождаться "y3: конец"
-- и прислать строки "y3:" из консоли.

local PORT, DEAD_PORT = 5031, 5039
local G = 1          -- группа соединения
local N = 300        -- повторов в серии
local TIMEOUT = 500  -- мс

local function say(text) print("y3: " .. text) end

-- Вызов под pcall с замером; шаг TimerRead на VRC около 15 мс.
local function timed(fn, ...)
  local t0 = TimerRead()
  local ok, a, b = pcall(fn, ...)
  return ok, a, b, TimerRead() - t0
end

local function good(ok, ret) return ok and type(ret) == "number" and ret >= 0 end

local function show(name, ok, a, b, ms)
  local text = name .. ": ok=" .. tostring(ok) .. " ret=" .. tostring(a)
  if type(b) == "table" then text = text .. " {" .. table.concat(b, ",") .. "}" end
  say(text .. " за " .. tostring(ms) .. " мс")
end

local function connect()
  show("ConnectMBC", timed(ConnectMBC, "127.0.0.1", PORT, G))
  pcall(SetSlaverMBC, 1, G)
  pcall(SetTimeOutMBC, TIMEOUT, G)
end

local function reconnect()
  show("CloseMBC", timed(CloseMBC, G))
  connect()
end

local function read(addr) return timed(ReadMBC, addr, "W", 1, G) end

local function mark(phase) pcall(WriteMBC, 0x1F00, "W", {phase}, G) end

local function series(phase, name, step)
  mark(phase)
  local t0, done, fails, first = TimerRead(), 0, 0, nil
  for i = 1, N do
    local ok, ret = step(i)
    if first == nil then first = tostring(ret) end
    done = i
    if not good(ok, ret) then
      fails = fails + 1
      if fails >= 5 then break end
    end
  end
  say(name .. ": " .. done .. " повторов за " .. tostring(TimerRead() - t0) .. " мс, отказов " .. fails ..
      ", первый ret=" .. first)
end

local function coord(fn)
  local ok, v = pcall(fn)
  if ok and type(v) == "number" then return math.floor(v * 1000 + 0.5) end
  return 0
end

local function pose() return {coord(RobotX), coord(RobotY), coord(RobotZ), coord(RobotRZ)} end

TimerOn()
say("start")
connect()

local fixed = pose()
say("поза x1000: " .. table.concat(fixed, ","))

series(1, "запись позы", function() return pcall(WriteMBC, 0x1000, "DW", fixed, G) end)
series(2, "чтение ленты", function() return pcall(ReadMBC, 0x1010, "DW", 1, G) end)
series(3, "полный цикл", function()
  local ok, ret = pcall(WriteMBC, 0x1000, "DW", pose(), G)
  if not good(ok, ret) then return ok, ret end
  return pcall(ReadMBC, 0x1010, "DW", 1, G)
end)

mark(4)
show("запись DW {1,-1,100000,-100000}", timed(WriteMBC, 0x1020, "DW", {1, -1, 100000, -100000}, G))
show("чтение тех же DW", timed(ReadMBC, 0x1020, "DW", 4, G))
show("запись W {-2}", timed(WriteMBC, 0x1028, "W", {-2}, G))
show("чтение W", read(0x1028))

mark(5)
show("чтение с задержкой сервера (таймаут 500)", read(0x1F10))
DELAY(2)  -- задержанный ответ уже пришёл и лежит в буфере
show("следующее чтение, ждём 4144", read(0x1030))
show("ещё одно, ждём 4145", read(0x1031))

reconnect()
mark(6)
show("запись, после которой сервер рвёт связь", timed(WriteMBC, 0x1F11, "W", {1}, G))
DELAY(0.5)
show("чтение по порванной связи", read(0x1032))
reconnect()
show("чтение после переподключения, ждём 4147", read(0x1033))

mark(7)
show("ConnectMBC на пустой порт", timed(ConnectMBC, "127.0.0.1", DEAD_PORT, 2))
pcall(CloseMBC, 2)
show("чтение по группе 1 после этого, ждём 4148", read(0x1034))

-- Пауза последней: по мануалу (12.3.2) после неё соединение может блокироваться на минуту.
mark(8)
DELAY(3)
show("после паузы 3 с, ждём 4149", read(0x1035))
DELAY(6)
local ok, ret, data, ms = read(0x1036)
show("после паузы 6 с, ждём 4150", ok, ret, data, ms)
reconnect()
ok, ret, data, ms = read(0x1037)
show("после Close+Connect, ждём 4151", ok, ret, data, ms)
if not good(ok, ret) then
  say("связь не восстановилась, жду 61 с")
  DELAY(61)
  reconnect()
  show("через минуту, ждём 4151", read(0x1037))
end

mark(99)
pcall(CloseMBC, G)
say("конец")
