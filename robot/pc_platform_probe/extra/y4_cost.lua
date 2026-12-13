-- y4: что занимает время в цикле «прочитать позу и отдать наружу». Без движения: серво не
-- включается, команд хода нет. Сервер на ПК не нужен.
-- Весь файл вставить в main.lua и нажать Run; дождаться "y4: конец" (около минуты).
-- Пишет только черновые регистры 0x1700..0x1709 и в конце обнуляет их.
--
-- Таймер читается только до и после всей серии. На VRC один вызов TimerRead() занимает, судя по
-- первой версии пробы, около 16 мс: внутри цикла он измерял бы сам себя.

local SCRATCH = 0x1700

local function say(text) print("y4: " .. text) end

local function series(name, n, body)
  local fails = 0
  local t0 = TimerRead()
  for _ = 1, n do
    if not pcall(body) then fails = fails + 1 end
  end
  local ms = TimerRead() - t0
  say(string.format("%s: n=%d, всего %d мс, %.3f мс на повтор, отказов %d", name, n, ms, ms / n, fails))
end

local function coord(fn)
  local ok, v = pcall(fn)
  if ok and type(v) == "number" then return math.floor(v * 1000 + 0.5) end
  return 0
end

local function pose() return {coord(RobotX), coord(RobotY), coord(RobotZ), coord(RobotRZ)} end

local fixed = {0, 0, 0, 0}

local function publish(p)
  for i = 1, 4 do WriteModbus(SCRATCH + (i - 1) * 2, "DW", p[i]) end
  ReadModbus(SCRATCH + 8, "DW")
end

TimerOn()
say("start")

series("пустой повтор", 5000, function() end)
series("TimerRead", 200, function() TimerRead() end)
series("RobotX", 300, function() RobotX() end)
series("RobotY", 300, function() RobotY() end)
series("RobotZ", 300, function() RobotZ() end)
series("RobotRZ", 300, function() RobotRZ() end)
series("четыре функции позы подряд", 300, pose)
series("ReadModbus", 5000, function() ReadModbus(SCRATCH, "W") end)
series("4 записи и чтение регистров, без позы", 2000, function() publish(fixed) end)
series("поза, 4 записи и чтение (канал А)", 300, function() publish(pose()) end)

for i = 0, 9 do WriteModbus(SCRATCH + i, "W", 0) end
say("конец")
