-- =====================================================================
--  Проба x1: знак ReadModbus (S9) и цена вызовов (S11). Самостоятельный main.lua.
--  Движения НЕТ. Ничего не исполняется, пока ПК не записал GO.
--
--  Блок результата 0x1600..0x16FF (обнуляется при старте):
--    0x1600 PROBE_ID=1  0x1601 STATE (1 ждёт GO, 2 идёт, 3 готово, 4 отказ, 5 ошибка)
--    0x1602 STEP (пишется ПЕРЕД рискованным вызовом)  0x1603 HEARTBEAT  0x1604 GO
--    0x1605, 0x1606 вход S9 (ПК пишет 32768 и 65535)  0x1607 N (0 → 1000)
--    0x1608 i32 что вернул ReadModbus для 0x1605; 0x160A i32 — для 0x1606
--    0x160C, 0x160D код S9: 1 число >= 0, 2 число < 0, 3 ошибка, 4 nil, 5 не число
--    0x1610..0x1614 обратное направление: WriteModbus -1, -32768, 32767, 32768, 65535
--    0x1615..0x1619 коды этих записей (1 принято, 2 ошибка)
--    0x161A i32 TimerRead после DELAY(0.2), мс (-1 нет таймера)
--    0x161D N быстрых, 0x161E N блочных, 0x161F N print
--    0x1620 + 8*i строка замера i: код, три серии i32 (мс всего), доп. поле
--      i: 0 пустой цикл, 1 ReadModbus, 2 WriteModbus, 3..5 MultiReadModbus 30/60/120,
--         6..8 MultiWriteModbus 30/60/120, 9 print
--      код: 1 замерено, 2 вызов бросил ошибку, 3 нет функции или таймера, 4 странный итог
--      доп.: MultiRead — длина вернувшейся таблицы; MultiWrite — 1 последнее слово
--            записалось, 2 не записалось
--    0x16C0..0x16DF хвост текста ошибки (2 символа на регистр)
--  STEP замера = 100 + 10*i + номер серии. Черновая область записи: 0x1700..0x1777
--  (вне блока результата; после пробы обнуляется).
-- =====================================================================

local PROBE = 1
local BASE, ID, STATE, STEP, HB, GO = 0x1600, 0x1600, 0x1601, 0x1602, 0x1603, 0x1604
local IN_A, IN_B, IN_N = 0x1605, 0x1606, 0x1607
local SCR = 0x1700
local ERRTEXT = 0x16C0
local N_DEFAULT, N_PRINT_MIN = 1000, 20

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
local function wtext(s)
  s = tostring(s)
  if #s > 64 then s = string.sub(s, #s - 63) end
  for i = 0, 31 do
    wr(ERRTEXT + i, (string.byte(s, 2 * i + 1) or 0) * 256 + (string.byte(s, 2 * i + 2) or 0))
  end
end

local hb = 0
local function beat()
  hb = (hb + 1) % 32768
  wr(HB, hb)
end

-- наличие проверяется сравнением с nil: каким type() отвечают встроенные функции, не доказано
local has_timer = TimerOn ~= nil and TimerRead ~= nil

-- ── S9: что читается из слова, в которое ПК записал 0x8000 и 0xFFFF ──
local function sign_one(addr, val_reg, code_reg, name)
  wr(STEP, 10)
  local ok, v = pcall(ReadModbus, addr, "W")
  local code
  if not ok then code = 3; wtext(v)
  elseif v == nil then code = 4
  elseif type(v) ~= "number" then code = 5
  elseif v < 0 then code = 2
  else code = 1 end
  if code <= 2 then wi32(val_reg, v) end
  wr(code_reg, code)
  print("x1 S9 " .. name .. ": " .. tostring(v) .. " код " .. code)
end

local function sign_back()
  local values = {-1, -32768, 32767, 32768, 65535}
  for i = 1, #values do
    wr(STEP, 20 + i)
    local ok, err = pcall(WriteModbus, 0x1610 + i - 1, "W", values[i])
    if not ok then wtext(err) end
    wr(0x1615 + i - 1, ok and 1 or 2)
    print("x1 S9 запись " .. values[i] .. ": " .. (ok and "принята" or "ошибка"))
  end
end

-- ── S11: цена вызовов ──
local function filled(n)
  local t = {}
  for i = 1, n do t[i] = i end
  return t
end

local last_read = nil

local function make_ops()
  local ops = {
    {name = "пустой цикл", n = "fast", need = true, fn = function() end},
    {name = "ReadModbus", n = "fast", need = ReadModbus, fn = function() ReadModbus(SCR, "W") end},
    {name = "WriteModbus", n = "fast", need = WriteModbus, fn = function() WriteModbus(SCR, "W", 1) end},
  }
  local sizes = {30, 60, 120}
  for i = 1, #sizes do
    local words = sizes[i]
    ops[#ops + 1] = {name = "MultiReadModbus " .. words, n = "multi", need = MultiReadModbus, read_words = words,
                     fn = function() last_read = MultiReadModbus(SCR, words, "W") end}
  end
  for i = 1, #sizes do
    local words = sizes[i]
    local data = filled(words)
    ops[#ops + 1] = {name = "MultiWriteModbus " .. words, n = "multi", need = MultiWriteModbus, write_words = words,
                     fn = function() MultiWriteModbus(SCR, words, "W", data) end}
  end
  ops[#ops + 1] = {name = "print", n = "print", need = print, fn = function() print("x1 print: строка замера") end}
  return ops
end

local function measure(index, op, n)
  local row = 0x1620 + 8 * index
  local code, extra = 1, 0
  if not op.need or not has_timer then code = 3 end
  for series = 1, 3 do
    local ms = -1
    if code == 1 or code == 4 then
      if op.write_words then wr(SCR + op.write_words - 1, 0) end
      last_read = nil
      beat()
      wr(STEP, 100 + 10 * index + series)
      local ok, err = pcall(function()
        TimerOn()
        for _ = 1, n do op.fn() end
        ms = TimerRead()
      end)
      if not ok or type(ms) ~= "number" then
        code, ms = 2, -1
        wtext(err)
      elseif op.read_words then
        extra = (type(last_read) == "table") and #last_read or -1
        if extra ~= op.read_words then code = 4 end
      elseif op.write_words then
        extra = (rd(SCR + op.write_words - 1) == op.write_words) and 1 or 2
        if extra ~= 1 then code = 4 end
      end
    end
    wi32(row + 1 + 2 * (series - 1), ms)
    print("x1 S11 " .. op.name .. " серия " .. series .. " n=" .. n .. " мс=" .. tostring(ms))
  end
  wr(row, code)
  wr(row + 7, extra)
  print("x1 S11 " .. op.name .. " код " .. code .. " доп " .. extra)
end

local function run()
  sign_one(IN_A, 0x1608, 0x160C, "0x8000")
  sign_one(IN_B, 0x160A, 0x160D, "0xFFFF")
  sign_back()

  local cal = -1
  if has_timer then
    wr(STEP, 30)
    local ok = pcall(TimerOn)
    DELAY(0.2)
    local ok2, v = pcall(TimerRead)
    if ok and ok2 and type(v) == "number" then cal = v end
  end
  wi32(0x161A, cal)
  print("x1 TimerRead после DELAY(0.2): " .. tostring(cal))

  local n_fast = rd(IN_N) or 0
  if n_fast < 1 or n_fast > 20000 then n_fast = N_DEFAULT end
  local counts = {fast = n_fast, multi = math.floor(n_fast / 5), print = math.floor(n_fast / 50)}
  if counts.print < N_PRINT_MIN then counts.print = N_PRINT_MIN end
  if counts.multi < 1 then counts.multi = 1 end
  wr(0x161D, counts.fast)
  wr(0x161E, counts.multi)
  wr(0x161F, counts.print)

  local ops = make_ops()
  for i = 1, #ops do measure(i - 1, ops[i], counts[ops[i].n]) end
end

-- ── старт ──
for a = BASE, BASE + 0xFF do wr(a, 0) end
wr(ID, PROBE)
wr(STATE, 1)
print("x1: жду GO (движения нет)")
while rd(GO) ~= 1 do
  beat()
  DELAY(0.05)
end
wr(STATE, 2)
local ok, err = pcall(run)
for a = SCR, SCR + 119 do wr(a, 0) end         -- убрать за собой черновую область
if ok then
  wr(STATE, 3)
  print("x1: готово")
else
  wtext(err)
  wr(STATE, 5)
  print("x1: ошибка " .. tostring(err))
end
while true do
  beat()
  DELAY(0.05)
end
