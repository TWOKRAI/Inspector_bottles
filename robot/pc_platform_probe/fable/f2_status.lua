-- f2: что программа робота может прочитать о серво, состоянии и входах/выходах.
--
-- Руку НЕ двигает. Выходы НЕ пишет. Выключает серво, включает и снова выключает: так видно,
-- какое чтение зависит от серво. В конце серво выключено.
-- !!! Если строка «f2: конец» НЕ напечатана, серво могло остаться включённым: выключить вручную.
-- ТОЛЬКО Virtual Robot: функции dio.*, motion.*, sys.* не описаны в руководстве, их параметры
-- здесь пробуются. Если программа встала, последняя строка «читаю ...» называет виновника.
do
  local function say(text) print("f2: " .. tostring(text)) end

  local LIMIT = 2500                -- длиннее этого строка печатается частью

  local function show(v, depth)
    local kind = type(v)
    -- адрес объекта меняется от вызова к вызову и дал бы ложное «изменилось»
    if kind == "function" or kind == "userdata" or kind == "thread" then return "<" .. kind .. ">" end
    if kind ~= "table" then return tostring(v) end
    if depth >= 4 then return "{...}" end
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys, function(a, b)
      local na, nb = type(a) == "number", type(b) == "number"
      if na and nb then return a < b end
      if na ~= nb then return na end
      return tostring(a) < tostring(b)
    end)
    local parts = {}
    for i = 1, #keys do
      parts[#parts + 1] = tostring(keys[i]) .. "=" .. show(v[keys[i]], depth + 1)
    end
    return "{" .. table.concat(parts, " ") .. "}"
  end

  -- Всё, что вернула функция, одной строкой.
  local function call(f, ...)
    if type(f) ~= "function" then return "нет функции" end
    local r = table.pack(pcall(f, ...))
    if not r[1] then return "ошибка: " .. tostring(r[2]):sub(1, 200) end
    if r.n == 1 then return "(ничего не вернула)" end
    local parts = {}
    for i = 2, r.n do parts[#parts + 1] = show(r[i], 0) end
    return table.concat(parts, ", ")
  end

  local function member(t, name)
    if type(t) == "table" then return t[name] end
    return nil
  end

  -- Номера каналов подряд; одинаковый ответ на всех каналах пишется один раз.
  local function channels(f, last)
    if type(f) ~= "function" then return "нет функции" end
    local values, same, errors = {}, true, 0
    for ch = 1, last do
      values[ch] = call(f, ch)
      if values[ch] ~= values[1] then same = false end
      if values[ch]:find("^ошибка:") then errors = errors + 1 end
    end
    if same then return "все 1.." .. last .. ": " .. values[1] end
    if errors == last then return "все 1.." .. last .. " с ошибкой, первая: " .. values[1] end
    local parts = {}
    for ch = 1, last do parts[ch] = ch .. "=" .. values[ch] end
    return table.concat(parts, " ")
  end

  local probes = {}
  local function add(name, read) probes[#probes + 1] = { name = name, read = read } end

  add("SafetyStatus()", function() return call(SafetyStatus) end)
  add("GetMotionStatus()", function() return call(GetMotionStatus) end)
  add("sys.GetBufState()", function() return call(member(sys, "GetBufState")) end)
  add("motion.GetAxisStatus()", function() return call(member(motion, "GetAxisStatus")) end)
  for axis = 1, 4 do
    add("motion.GetAxisStatus(" .. axis .. ")",
      function() return call(member(motion, "GetAxisStatus"), axis) end)
  end

  for _, g in ipairs({ { "SysDI", 16 }, { "SysDO", 16 }, { "UserDI", 24 }, { "UserDO", 12 } }) do
    local one, many = "Get" .. g[1], "Get" .. g[1] .. "s"
    add("dio." .. many .. "()", function() return call(member(dio, many)) end)
    add("dio." .. one .. "(1.." .. g[2] .. ")",
      function() return channels(member(dio, one), g[2]) end)
  end

  -- DI и DO по руководству (стр. 81-83). DO только с одним аргументом: это чтение.
  add("DI(1..24)", function() return channels(DI, 24) end)
  add("DO(1..12)", function() return channels(DO, 12) end)

  -- Строка для печати: короткая целиком, длинная куском начиная с from.
  local function cut(s, from)
    if #s <= LIMIT then return s end
    from = math.max(1, from or 1)
    return "[с " .. from .. " из " .. #s .. "] " .. s:sub(from, from + LIMIT - 1)
  end

  local function first_diff(x, y)
    for i = 1, math.max(#x, #y) do
      if x:byte(i) ~= y:byte(i) then return i end
    end
    return math.huge
  end

  local failed = {}                 -- проходы, где команда серво не прошла

  local function pass(servo, title, verbose)
    say("переключаю серво: " .. title)
    local ok, err = pcall(servo)
    if not ok then
      failed[#failed + 1] = title
      say(title .. ": команда серво не прошла: " .. tostring(err))
    end
    DELAY(1)
    say("--- проход " .. title)
    local got = {}
    for i, p in ipairs(probes) do
      say("читаю " .. p.name)       -- во всех проходах: при остановке виден виновник
      got[i] = p.read()
      if verbose then say(p.name .. " = " .. cut(got[i])) end
    end
    return got
  end

  local a = pass(RobotServoOff, "A, серво выключено", true)
  local b = pass(RobotServoOn, "B, серво включено", false)
  local c = pass(RobotServoOff, "C, серво снова выключено", false)

  say("--- что изменилось между проходами")
  local changed = 0
  for i, p in ipairs(probes) do
    if a[i] ~= b[i] or a[i] ~= c[i] then
      changed = changed + 1
      local from = math.min(first_diff(a[i], b[i]), first_diff(a[i], c[i])) - 40
      say(p.name)
      say("   A: " .. cut(a[i], from))
      say("   B: " .. cut(b[i], from))
      say("   C: " .. cut(c[i], from))
    end
  end
  say("изменилось чтений: " .. changed .. " из " .. #probes)
  for _, title in ipairs(failed) do
    say("ВНИМАНИЕ: в проходе «" .. title .. "» серво не переключилось, сравнение ничего не доказывает")
  end
  if #failed > 0 then say("проверьте серво вручную: оно может быть включено") end
  say("конец")
end
