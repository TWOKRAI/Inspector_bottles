-- Проба x3b (PROBE_ID=8): почему не создаётся SocketServer. Движения НЕТ, одна задача.
-- Разделяет «не те аргументы» и «на этом контроллере нет Ethernet free protocol».
-- 0x1600 ID  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово)  0x1602 STEP = номер варианта,
-- пишется ПЕРЕД вызовом  0x1603 HEARTBEAT  0x1604 GO
-- 0x1608..0x160C коды вариантов 1..5: 0 не дошли, 1 вернул объект, 2 ошибка,
--   3 nil/false, 4 функции нет
-- 0x1610 + 24*(i-1): последние 48 байт текста ошибки варианта i (по 2 байта на регистр).
-- Полный текст — в окне Output.

local objects = {}                             -- держим созданное, чтобы сервер не закрылся
local hb = 0

local function wr(addr, v)
  v = math.floor(v) % 65536
  if v >= 32768 then v = v - 65536 end
  pcall(WriteModbus, addr, "W", v)
end

local function beat()
  hb = (hb + 1) % 32768
  wr(0x1603, hb)
end

local function report(i, code, text)
  wr(0x1608 + i - 1, code)
  local s = tostring(text)
  for from = 1, #s, 100 do                     -- print режет строку на 128 символах
    print("x3b вариант " .. i .. " код " .. code .. ": " .. string.sub(s, from, from + 99))
  end
  if code ~= 2 then return end
  if #s > 48 then s = string.sub(s, #s - 47) end
  for k = 0, 23 do
    wr(0x1610 + 24 * (i - 1) + k, (string.byte(s, 2 * k + 1) or 0) * 256 + (string.byte(s, 2 * k + 2) or 0))
  end
end

local function try(i, call)
  wr(0x1602, i)
  beat()
  local ok, obj = pcall(call)
  if not ok then
    report(i, 2, obj)
  elseif obj then
    objects[i] = obj
    report(i, 1, obj)
  else
    report(i, 3, obj)
  end
end

local function server(i, call)
  if SocketServer == nil then report(i, 4, "нет SocketServer") else try(i, call) end
end

for a = 0x1600, 0x16FF do wr(a, 0) end
wr(0x1600, 8)
wr(0x1601, 1)
print("x3b: жду GO (движения нет)")
while true do
  local ok, go = pcall(ReadModbus, 0x1604, "W")
  if ok and go == 1 then break end
  beat()
  DELAY(0.05)
end
wr(0x1601, 2)

server(1, function() return SocketServer(5300) end)
server(2, function() return SocketServer(5301, nil, nil, nil, 1) end)
server(3, function() return SocketServer(5302, ";", "\r\n", "ok", 1) end)
server(4, function() return SocketServer(5304, ",", "*", "ok", 1) end)
if SocketClass == nil then
  report(5, 4, "нет SocketClass")
else
  try(5, function() return SocketClass("127.0.0.1", 5303, nil, "\r\n", nil, 0.1, 1) end)
end

wr(0x1601, 3)
print("x3b: готово")
while true do
  beat()
  DELAY(0.05)
end
