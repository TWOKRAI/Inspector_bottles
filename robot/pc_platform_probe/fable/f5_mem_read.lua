-- f5: читают ли функции mem.DH.Read* и mem.mb3.Read* системные регистры, где ПК видит серво.
--
-- Руку НЕ двигает. Выходы НЕ пишет. Из mem зовёт ТОЛЬКО функции с именем Read*/MultiRead*.
-- Пишет ДВА пользовательских регистра 0x17F0, 0x17F1 (метки для проверки самого чтения).
-- Серво: выключить, включить, выключить.
-- ТОЛЬКО Virtual Robot (mem.* не описаны в руководстве).
-- !!! Если строка «f5: конец» НЕ напечатана, серво могло остаться включённым: выключить вручную.
do
  local function say(text) print("f5: " .. tostring(text)) end

  local MARK_ADDR, MARK, MARK2 = 0x17F0, 1234, 4321
  -- 0x0213 = 1, пока проект идёт: контроль чтения системной области, не зависящий от серво.
  local ADDRS = { MARK_ADDR, 0x0018, 0x0006, 0x0967, 0x0E88, 0x0F92, 0x0213, 0x00F0 }
  local PC_SEES = "ПК видел (серво выкл/вкл): 0018=0/1 0006=0/257 0967=0/1024 0E88=0/2139 0F92=151/87; 0213=1"

  local METHODS = {
    { "DH", "Read16" }, { "DH", "Read32" },
    { "DH", "MultiRead16", 2 }, { "DH", "MultiRead32", 2 },
    { "mb3", "Read8" }, { "mb3", "Read16" }, { "mb3", "Read32" },
    { "mb3", "MultiRead8", 2 }, { "mb3", "MultiRead16", 2 }, { "mb3", "MultiRead32", 2 },
  }

  local function one(v)
    local kind = type(v)
    if kind == "number" or kind == "string" or kind == "boolean" or kind == "nil" then
      return (tostring(v):sub(1, 24))
    end
    if kind == "table" then
      -- Все ключи по порядку: формат результата неизвестен (счёт может идти с нуля или по именам).
      local keys = {}
      for k in pairs(v) do keys[#keys + 1] = k end
      table.sort(keys, function(p, q)
        if type(p) == "number" and type(q) == "number" then return p < q end
        return tostring(p) < tostring(q)
      end)
      local parts = {}
      for i = 1, math.min(#keys, 8) do
        local x = v[keys[i]]
        local t = type(x)
        local shown = (t == "number" or t == "string" or t == "boolean") and tostring(x):sub(1, 24)
          or ("<" .. t .. ">")
        parts[i] = tostring(keys[i]) .. "=" .. shown
      end
      if #keys > 8 then parts[#parts + 1] = "ещё " .. (#keys - 8) end
      return "{" .. table.concat(parts, ";") .. "}"
    end
    return "<" .. kind .. ">"
  end

  local errors, error_order = {}, {}

  -- Ошибка не значение: в сравнение не идёт, её текст печатается один раз в конце.
  local function remember(name, text)
    text = tostring(text)
    local key = name .. "|" .. text:gsub("%d+", "#")
    if not errors[key] then
      errors[key] = name .. ": " .. text:sub(1, 220)
      error_order[#error_order + 1] = key
    end
  end

  -- Возвращает строку со значением или nil, если вызов не удался.
  local function read(name, f, addr, count)
    local r
    if count then
      r = table.pack(pcall(f, addr, count))
    else
      r = table.pack(pcall(f, addr))
    end
    if not r[1] then
      remember(name, r[2])
      return nil
    end
    if r.n == 1 then return "пусто" end
    -- Отказ, возвращённый значением (nil, "текст"), тоже ошибка, а не прочитанное.
    if r.n >= 3 and not r[2] and type(r[3]) == "string" then
      remember(name, r[3])
      return nil
    end
    local parts = {}
    for i = 2, math.min(r.n, 5) do parts[#parts + 1] = one(r[i]) end
    return table.concat(parts, ",")
  end

  local function find(group, fname)
    if type(mem) ~= "table" or type(mem[group]) ~= "table" then return nil end
    local f = mem[group][fname]
    if type(f) ~= "function" then return nil end
    return f
  end

  local failed = {}

  local function pass(servo, title)
    say("переключаю серво: " .. title)
    if not pcall(servo) then failed[#failed + 1] = title end
    DELAY(2)
    local got = {}
    for i, m in ipairs(METHODS) do
      local name = m[1] .. "." .. m[2]
      got[i] = {}
      local f = find(m[1], m[2])
      if not f then
        say(name .. ": функции нет")
      else
        say("читаю " .. name .. " (" .. title .. ")")
        local parts = {}
        for j, a in ipairs(ADDRS) do
          got[i][j] = read(name, f, a, m[3])
          parts[j] = string.format("%04X=%s", a, got[i][j] or "ошибка")
        end
        say("   " .. table.concat(parts, " "))
      end
    end
    return got
  end

  say(PC_SEES)
  say("метка выглядит так: Read16=1234, Read32=283182290, Read8=210 или 4, MultiRead16=1234 и 4321")
  for k, a in ipairs({ MARK_ADDR, MARK_ADDR + 1 }) do
    local ok, err = pcall(WriteModbus, a, "W", k == 1 and MARK or MARK2)
    say(string.format("метка в %04X: %s", a, ok and "записана" or ("ОШИБКА " .. tostring(err):sub(1, 120))))
  end

  local a = pass(RobotServoOff, "A выкл")
  local b = pass(RobotServoOn, "B вкл")
  local c = pass(RobotServoOff, "C выкл")

  local function has_data(v) return v ~= nil and v ~= "пусто" and v ~= "nil" end

  say("--- итог")
  local follows, changes, compared, partial, total = 0, 0, 0, 0, 0
  for i, m in ipairs(METHODS) do
    local name = m[1] .. "." .. m[2]
    for j, addr in ipairs(ADDRS) do
      local x, y, z = a[i][j], b[i][j], c[i][j]
      local line = string.format("%s %04X: %s -> %s -> %s",
        name, addr, x or "ошибка", y or "ошибка", z or "ошибка")
      local any = x ~= nil or y ~= nil or z ~= nil
      if j == 1 then
        if any then say("по метке: " .. line) end
      else
        total = total + 1
        if addr == 0x0213 and any then say("проект идёт (ждём 1): " .. line) end
        if x and y and z then
          if has_data(x) or has_data(y) or has_data(z) then compared = compared + 1 end
          if x ~= y or y ~= z then
            if x == z then
              follows = follows + 1
              say("СЛЕДИТ ЗА СЕРВО: " .. line)
            else
              changes = changes + 1
              say("МЕНЯЕТСЯ: " .. line)
            end
          end
        elseif any then
          partial = partial + 1
          say("НЕ ВО ВСЕХ ПРОХОДАХ: " .. line)
        end
      end
    end
  end
  for _, key in ipairs(error_order) do say("ошибка " .. errors[key]) end
  say("сравнено чтений с данными: " .. compared .. " из " .. total ..
    "; прочитано не во всех проходах: " .. partial)
  say("чтений, следящих за серво: " .. follows .. "; меняющихся иначе: " .. changes)
  if compared + partial == 0 then say("НИЧЕГО НЕ ПРОЧИТАНО: нули выше не говорят о серво") end
  for _, title in ipairs(failed) do say("ВНИМАНИЕ: серво не переключилось в проходе " .. title) end
  if #failed > 0 then say("проверьте серво вручную") end
  say("конец")
end
