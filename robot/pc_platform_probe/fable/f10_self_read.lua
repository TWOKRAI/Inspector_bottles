-- f10: читает ли программа регистры СОБСТВЕННОГО контроллера, подключившись как Modbus-клиент.
--
-- !!! ТОЛЬКО Virtual Robot. В настоящий робот НЕ загружать.
-- Руку НЕ двигает. Включает и выключает серво. Выходы НЕ пишет.
-- Пишет один пользовательский регистр 0x17F0 (метка: доказывает, что читается свой контроллер).
--
-- Весь файл вставить в main.lua и нажать Run. Pause НЕ нажимать: по руководству RL 12.3.2
-- соединение без обмена дольше 4 с блокируется на минуту. Прислать строки "f10:" из консоли.
do
  local IP, PORT, STATION, GROUP = "127.0.0.1", 504, 2, 1
  local MARK = 0x17F0
  local LIST = { MARK, 0x0018, 0x0006, 0x0213, 0x9800, 0x9C00, 0x014E }
  -- 0018 серво (найден опытом); 0006 серво J1-J2 по таблице Delta; 0213 состояние программы;
  -- 9800/9C00 System DI/DO; 014E код аварии J3
  local READS = 200
  local touched = false -- проба уже командовала серво

  local function say(text) print("f10: " .. tostring(text)) end

  local function call(name, fn, ...)
    local ok, a = pcall(fn, ...)
    say(name .. (ok and (" -> " .. tostring(a)) or (" ошибка Lua: " .. tostring(a):sub(1, 150))))
    if ok then return a end
    return nil
  end

  local function read(addr)
    local ok, ret, data = pcall(ReadMBC, addr, "W", 1, GROUP)
    if not ok then return nil, "ошибка Lua: " .. tostring(ret):sub(1, 100) end
    if ret == 1 and type(data) == "table" then return data[1] end
    return nil, "отказ ret=" .. tostring(ret)
  end

  -- один проход: метка, затем все адреса; возвращает значения по адресам
  local function pass(label, mark)
    local ok, err = pcall(WriteModbus, MARK, "W", mark)
    if not ok then say("метка не записана: " .. tostring(err):sub(1, 100)) end
    local values, parts = {}, {}
    for _, addr in ipairs(LIST) do
      local v, why = read(addr)
      values[addr] = v
      parts[#parts + 1] = string.format("%04X=%s", addr, v ~= nil and tostring(v) or why)
      if v == nil and addr == MARK then break end -- связи нет, остальное не опрашивать
    end
    say(label .. " (метка " .. mark .. "): " .. table.concat(parts, "  "))
    return values
  end

  -- false: команда серво не прошла или чтение отказало, дальше проверять нечего
  local function servo(fn, name, want)
    touched = true
    local ok, err = pcall(fn)
    if not ok then
      say(name .. " отказал: " .. tostring(err):sub(1, 120))
      return false
    end
    for n = 0, 20 do
      local v, why = read(0x0018)
      if v == nil then
        say(name .. ": 0018 не читается, " .. why)
        return false
      end
      if v == want then
        say(name .. ": 0018 стал " .. want .. ", опросов " .. n)
        return true
      end
      DELAY(0.05)
    end
    say(name .. ": 0018 не стал " .. want .. " за 21 опрос")
    return true
  end

  local function timing()
    local ok, err = pcall(function()
      TimerOn()
      local t0, done, good = TimerRead(), 0, 0
      for _ = 1, READS do
        done = done + 1
        if read(0x0018) == nil then break end
        good = good + 1
      end
      say(string.format("%d чтений за %s мс, удачных %d", done, tostring(TimerRead() - t0), good))
    end)
    if not ok then say("замер времени не вышел: " .. tostring(err):sub(1, 120)) end
  end

  local function unchecked(why)
    say("ВЕРДИКТ: серво НЕ ПРОВЕРЕНО: " .. why)
  end

  local function follows(addr, on_value, off1, on, off2)
    local name = string.format("серво по %04X", addr)
    local a, b, c = off1[addr], on[addr], off2[addr]
    if a == nil or b == nil or c == nil then
      say("ВЕРДИКТ: " .. name .. " НЕ ПРОВЕРЕНО: не все три чтения прошли")
    elseif a == 0 and b == on_value and c == 0 then
      say(string.format("ВЕРДИКТ: %s СЛЕДИТ (0, %d, 0)", name, on_value))
    else
      say(string.format("ВЕРДИКТ: %s НЕ следит: %d, %d, %d", name, a, b, c))
    end
  end

  local function body()
    call("SetSlaverMBC", SetSlaverMBC, STATION, GROUP)
    call("SetTimeOutMBC", SetTimeOutMBC, 200, GROUP)
    local a = pass("A0", 1111)
    if a[MARK] ~= 1111 then
      say("ВЕРДИКТ: свой контроллер НЕ читается (метка не совпала); серво не трогаю")
      return
    end
    local steps = {
      { RobotServoOff, "RobotServoOff", 0, "A серво выкл", 2222 },
      { RobotServoOn, "RobotServoOn", 1, "B серво вкл", 3333 },
      { RobotServoOff, "RobotServoOff", 0, "C серво выкл", 4444 },
    }
    local got = {}
    for i, s in ipairs(steps) do
      if not servo(s[1], s[2], s[3]) then
        return unchecked("шаг " .. s[2] .. " не выполнен, см. строки выше")
      end
      DELAY(1)
      got[i] = pass(s[4], s[5])
      if got[i][MARK] ~= s[5] then
        return unchecked("в проходе «" .. s[4] .. "» метка не совпала или не прочиталась")
      end
    end
    timing()
    say("ВЕРДИКТ: свой контроллер ЧИТАЕТСЯ (метки 2222, 3333, 4444 совпали)")
    follows(0x0018, 1, got[1], got[2], got[3])
    follows(0x0006, 257, got[1], got[2], got[3])
  end

  say("старт: ConnectMBC = " .. type(ConnectMBC))
  local ret = call("ConnectMBC " .. IP .. ":" .. PORT, ConnectMBC, IP, PORT, GROUP)
  if ret == 0 then
    local ok, err = pcall(body)
    if not ok then say("проба прервалась: " .. tostring(err):sub(1, 150)) end
    call("CloseMBC", CloseMBC, GROUP)
    if touched and not pcall(RobotServoOff) then say("ВНИМАНИЕ: выключите серво вручную") end
  else
    say("ВЕРДИКТ: к своему контроллеру не подключились; серво не трогаю")
  end
  say("конец")
end
