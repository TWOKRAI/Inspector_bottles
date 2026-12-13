-- y2: достаёт ли ConnectMBC из Virtual Robot до Modbus-сервера на ПК. Без движения.
-- Перед запуском на ПК должен слушать y2_server.py (127.0.0.1:5030).
-- Весь файл вставить в main.lua и нажать Run; прислать строки "y2:" из консоли.

local PORT = 5030

local function try(name, fn, ...)
  local ok, a, b = pcall(fn, ...)
  local text = tostring(a)
  if type(b) == "table" then text = text .. " {" .. table.concat(b, ",") .. "}" end
  print("y2: " .. name .. " ok=" .. tostring(ok) .. " -> " .. text)
  return ok, a
end

print("y2: start, ConnectMBC = " .. type(ConnectMBC))
local ok, ret = try("ConnectMBC", ConnectMBC, "127.0.0.1", PORT, 1)
if ok and ret == 0 then
  try("SetSlaverMBC", SetSlaverMBC, 1, 1)
  try("SetTimeOutMBC", SetTimeOutMBC, 500, 1)
  try("WriteMBC", WriteMBC, 0x1000, "W", {11, 22, 33}, 1)
  try("ReadMBC", ReadMBC, 0x1010, "W", 3, 1)
  try("CloseMBC", CloseMBC, 1)
end
print("y2: конец")
