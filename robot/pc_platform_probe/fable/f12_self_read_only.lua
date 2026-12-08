-- f12: ТОЛЬКО ЧТЕНИЕ. Читает ли программа регистры своего контроллера (для настоящего робота).
--
-- Руку НЕ двигает, серво НЕ командует, выходы НЕ пишет, по Modbus только читает.
-- Единственная запись: свой пользовательский регистр 0x17F0 (метка), потом возвращается прежнее значение.
--
-- Порядок: сначала репетиция на Virtual Robot. На настоящем роботе — только по решению владельца:
--   1) сохранить рабочий проект;
--   2) ПК-приложение выключить, лента и робот стоят, человек у кнопки аварийного стопа;
--   3) создать ОТДЕЛЬНЫЙ новый проект и вставить весь файл в его main.lua (рабочий проект не править);
--   4) помнить: сам Run включает системный выход «проект выполняется», внешние устройства на нём
--      могут отреагировать;
--   5) Run и дождаться «конец». Pause и Stop до «конец» НЕ нажимать (кроме аварии): иначе метка не
--      вернётся, а соединение может заблокироваться на минуту;
--   6) прислать строки "f12:" и снимок вкладки System IO;
--   7) вернуть рабочий проект.
--
-- Если по 127.0.0.1 не подключится, можно вписать в OWN_IP сетевой адрес ЭТОГО ЖЕ контроллера.
-- На Virtual Robot OWN_IP оставить пустым.
do
  local OWN_IP = ""
  local PORTS = { 502, 504 }
  local STATIONS = { 2, 1 }
  local MARK = 0x17F0
  local READS = 200

  local function say(text) print("f12: " .. tostring(text)) end

  local LIST = {
    { 0x0006, "серво J1-J2" }, { 0x0007, "серво J3-J4" }, { 0x0018, "серво (не из таблицы)" },
    { 0x00E0, "движение" }, { 0x0138, "функц. пауза" }, { 0x0139, "режим" }, { 0x013B, "пульт" },
    { 0x0202, "готов" }, { 0x0213, "программа" },
    { 0x014C, "авария J1" }, { 0x014D, "авария J2" }, { 0x014E, "авария J3" }, { 0x014F, "авария J4" },
    { 0x01E0, "авария группы" }, { 0x01FF, "авария контроллера" }, { 0x020E, "предупреждение" },
    { 0x02FA, "User DI мл." }, { 0x02FB, "User DI ст." }, { 0x02FC, "User DO мл." }, { 0x02FD, "User DO ст." },
    { 0x9800, "System DI" }, { 0x9C00, "System DO" },
  }
  local POSE = { { 0x00F0, "X" }, { 0x00F2, "Y" }, { 0x00F4, "Z" }, { 0x00FA, "RZ" } }

  -- для "DW" симулятор возвращает ret=2 (два слова), по руководству ждали бы 1: принимаем оба
  -- и печатаем всё, что пришло
  local function read(addr, size)
    local ok, ret, data = pcall(ReadMBC, addr, size or "W", 1, 1)
    if not ok then return nil, "ошибка Lua: " .. tostring(ret):sub(1, 100) end
    if type(data) == "table" and data[1] ~= nil then
      if size == "DW" and (ret == 1 or ret == 2) then
        local parts = {}
        for i, v in ipairs(data) do parts[i] = tostring(v) end
        return "ret=" .. ret .. ", данные: " .. table.concat(parts, "; ")
      end
      if ret == 1 then return data[1] end
    end
    return nil, "отказ ret=" .. tostring(ret)
  end

  local function close() pcall(CloseMBC, 1) end

  -- true, если через соединение видны обе метки, записанные напрямую.
  -- Второе значение: причина отказа; третье: метка не записалась (проверки не было)
  local function own()
    for _, mark in ipairs({ 1111, 2222 }) do
      if not pcall(WriteModbus, MARK, "W", mark) then return false, "метка не записана", true end
      local v, why = read(MARK)
      if v ~= mark then return false, why or ("прочитано " .. tostring(v) .. " вместо " .. mark) end
    end
    return true
  end

  -- перебор адресов и портов; true и соединение остаётся открытым.
  -- nil: проверить не удалось
  local function find()
    local ips = { "127.0.0.1" }
    if OWN_IP ~= "" then ips[2] = OWN_IP end
    for _, ip in ipairs(ips) do
      for _, port in ipairs(PORTS) do
        local name = ip .. ":" .. port
        close()
        pcall(SetTimeOutMBC, 500, 1)
        local ok, ret = pcall(ConnectMBC, ip, port, 1)
        say("ConnectMBC " .. name .. (ok and (" -> " .. tostring(ret)) or (" ошибка Lua: " .. tostring(ret):sub(1, 100))))
        if ok and ret == 0 then
          for _, station in ipairs(STATIONS) do
            local called, set = pcall(SetSlaverMBC, station, 1)
            local station_ok = called and set == 0
            if not station_ok then say("SetSlaverMBC " .. station .. " не принят: " .. tostring(set):sub(1, 100)) end
            local mine, why, unwritten = own()
            say(name .. " станция " .. station .. ": " .. (mine and "метки совпали" or why))
            if unwritten then
              say("ВЕРДИКТ: НЕ ПРОВЕРЕНО, метка не записана")
              return nil
            end
            if mine then
              say("ВЕРДИКТ: свой контроллер ЧИТАЕТСЯ через " .. name
                .. (station_ok and (", станция " .. station) or ", номер станции неизвестен (SetSlaverMBC не принят)"))
              return true
            end
          end
        end
      end
    end
    return false
  end

  local function report()
    for _, item in ipairs(LIST) do
      local v, why = read(item[1])
      say(string.format("%04X %s = %s", item[1], item[2], v ~= nil and tostring(v) or why))
    end
    for _, item in ipairs(POSE) do
      local v, why = read(item[1], "DW")
      say(string.format("%04X %s (DW) = %s", item[1], item[2], v ~= nil and tostring(v) or why))
    end
    local ok, err = pcall(function()
      TimerOn()
      local t0, done, good = TimerRead(), 0, 0
      for _ = 1, READS do
        done = done + 1
        if read(0x0006) == nil then break end
        good = good + 1
      end
      say(string.format("%d чтений за %s мс, удачных %d", done, tostring(TimerRead() - t0), good))
    end)
    if not ok then say("замер времени не вышел: " .. tostring(err):sub(1, 120)) end
  end

  say("старт: только чтение; ConnectMBC = " .. type(ConnectMBC))
  local had, before = pcall(ReadModbus, MARK, "W")
  if not had or type(before) ~= "number" then
    say("ВЕРДИКТ: 0x17F0 не читается напрямую, метку не пишу; НЕ ПРОВЕРЕНО")
  else
    say("прежнее значение 0x17F0 = " .. before)
    local ok, err = pcall(function()
      local found = find()
      if found then
        report()
      elseif found == false then
        say("ВЕРДИКТ: свой контроллер НЕ читается ни одним из вариантов")
      end
    end)
    if not ok then say("проба прервалась: " .. tostring(err):sub(1, 150)) end
    close()
    if not pcall(WriteModbus, MARK, "W", before) then
      say("ВНИМАНИЕ: не вернул 0x17F0, прежнее значение " .. before)
    end
  end
  say("конец")
end
