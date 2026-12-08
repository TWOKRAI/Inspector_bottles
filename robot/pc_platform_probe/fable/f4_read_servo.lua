-- f4: может ли программа сама прочитать регистры, в которых ПК видит серво (0x0018, 0x0006...).
--
-- Руку НЕ двигает. Выходы НЕ пишет. Пишет ОДИН пользовательский регистр 0x17F0 (метка для
-- проверки самого способа чтения). Серво: выключить, включить, выключить.
-- ТОЛЬКО Virtual Robot (scReadModbusDH*, mem.* не описаны в руководстве).
-- !!! Если строка «f4: конец» НЕ напечатана, серво могло остаться включённым: выключить вручную.
do
  local function say(text) print("f4: " .. tostring(text)) end

  local MARK_ADDR, MARK = 0x17F0, 1234
  local ADDRS = { MARK_ADDR, 0x0018, 0x0006, 0x0007, 0x0213 }

  local function one(v)
    local kind = type(v)
    if kind == "number" or kind == "string" or kind == "boolean" or kind == "nil" then
      return (tostring(v):sub(1, 40))
    end
    return "<" .. kind .. ">"
  end

  local function call(f, ...)
    if type(f) ~= "function" then return "нет" end
    local r = table.pack(pcall(f, ...))
    if not r[1] then return "ошибка(" .. tostring(r[2]):sub(1, 90) .. ")" end
    if r.n == 1 then return "пусто" end
    local parts = {}
    for i = 2, math.min(r.n, 5) do parts[#parts + 1] = one(r[i]) end
    return table.concat(parts, ",")
  end

  local function mem_table(name)
    if type(mem) ~= "table" then return nil end
    return mem[name]
  end

  local function index(name, a)
    local t = mem_table(name)
    if type(t) ~= "table" and type(t) ~= "userdata" then return "нет" end
    local ok, v = pcall(function() return t[a] end)
    if not ok then return "ошибка(" .. tostring(v):sub(1, 90) .. ")" end
    return one(v)
  end

  local methods = {
    { "ReadModbus W", function(a) return call(ReadModbus, a, "W") end },
    { "ReadModbus DW", function(a) return call(ReadModbus, a, "DW") end },
    { "scReadModbusDH16", function(a) return call(scReadModbusDH16, a) end },
    { "scReadModbusDH32", function(a) return call(scReadModbusDH32, a) end },
    { "mem.DH[a]", function(a) return index("DH", a) end },
    { "mem.mb3[a]", function(a) return index("mb3", a) end },
    { "mem.PT[a]", function(a) return index("PT", a) end },
  }

  -- Что вообще лежит в mem.*: тип и первые имена.
  local function describe(name)
    local t = mem_table(name)
    if type(t) ~= "table" then say("mem." .. name .. ": " .. type(t)) return end
    local keys, total = {}, 0
    pcall(function()
      for k in pairs(t) do
        total = total + 1
        if #keys < 15 then keys[#keys + 1] = one(k) end
      end
    end)
    local meta = getmetatable(t)
    local hooks = {}
    if type(meta) == "table" then
      for k in pairs(meta) do hooks[#hooks + 1] = one(k) end
    end
    say("mem." .. name .. ": ключей " .. total .. " [" .. table.concat(keys, " ") ..
      "] метатаблица [" .. table.concat(hooks, " ") .. "]")
  end

  local failed = {}

  local function pass(servo, title)
    say("переключаю серво: " .. title)
    if not pcall(servo) then failed[#failed + 1] = title end
    DELAY(2)
    local got = {}
    for i, m in ipairs(methods) do
      got[i] = {}
      say("читаю " .. m[1] .. " (" .. title .. ")")
      local parts = {}
      for j, a in ipairs(ADDRS) do
        got[i][j] = m[2](a)
        parts[j] = string.format("%04X=%s", a, got[i][j])
      end
      say("   " .. table.concat(parts, " "))
    end
    return got
  end

  describe("DH")
  describe("mb3")
  describe("PT")
  say("метка: WriteModbus(0x17F0) -> " .. call(WriteModbus, MARK_ADDR, "W", MARK))

  local a = pass(RobotServoOff, "A выкл")
  local b = pass(RobotServoOn, "B вкл")
  local c = pass(RobotServoOff, "C выкл")

  say("--- итог")
  local found = 0
  for i, m in ipairs(methods) do
    if a[i][1] == tostring(MARK) then say(m[1] .. ": метку читает") end
    for j = 2, #ADDRS do
      if a[i][j] ~= b[i][j] and a[i][j] == c[i][j] then
        found = found + 1
        say(string.format("СЛЕДИТ ЗА СЕРВО: %s %04X: %s -> %s -> %s",
          m[1], ADDRS[j], a[i][j], b[i][j], c[i][j]))
      end
    end
  end
  say("чтений, следящих за серво: " .. found)
  for _, title in ipairs(failed) do say("ВНИМАНИЕ: серво не переключилось в проходе " .. title) end
  if #failed > 0 then say("проверьте серво вручную") end
  say("конец")
end
