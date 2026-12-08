-- f13: ВКЛЮЧАЕТ И ВЫКЛЮЧАЕТ СЕРВО. Следят ли регистры 0006/0007 за серво и сколько длится
-- подключение программы к своему контроллеру (ворота G5 (б), (в) проекта fw-fable).
--
-- Движения не командует, выходы не пишет, по Modbus (к себе) только читает.
-- КОМАНДУЕТ СЕРВО: RobotServoOff / RobotServoOn, 3 цикла. Дойдя до конца, оставляет серво выключенным.
-- Вместе с серво переключаются СИСТЕМНЫЕ выходы (на Virtual Robot — DO 2 и 8), всего 7 команд.
-- Пишет только свой пользовательский регистр 0x17F0 (метка), потом возвращает прежнее значение.
--
-- Порядок: сначала репетиция на Virtual Robot. На настоящем роботе — только по решению владельца
-- и ПОСЛЕ успешной f12:
--   1) сохранить рабочий проект;
--   2) ПК-приложение выключить, лента стоит, в рабочей зоне никого и ничего; сбросить аварии (при
--      ненулевом коде проба серво не тронет); убедиться, что к системным выходам «Servo ON» не
--      подключено ничего, что сработает само;
--   3) человек у кнопки аварийного стопа смотрит на руку: при включении и выключении серво щёлкают
--      тормоза, рука (особенно ось Z) может чуть сместиться — на этом роботе не проверено;
--   4) создать ОТДЕЛЬНЫЙ новый проект и вставить весь файл в его main.lua;
--   5) Run: сам Run включает системный выход «проект выполняется»;
--   6) дождаться «конец». Pause и Stop не нажимать (кроме аварии). Строки «конец» нет (стоп, авария,
--      программа встала) — серво выключить самому в DRAStudio;
--   7) СМОТРЕТЬ САМОМУ: сколько раз включалось серво (щелчки, индикатор в DRAStudio). Проба видит
--      только регистр и не знает, что сделали моторы;
--   8) прислать строки "f13:" и свои наблюдения, вернуть рабочий проект.
--
-- OWN_IP: сетевой адрес ЭТОГО ЖЕ контроллера, если по 127.0.0.1 не подключится.
do
  local OWN_IP = ""
  local PORTS = { 502, 504 }
  local STATIONS = { 2, 1 }
  local MARK = 0x17F0
  local CYCLES = 3
  local CONNECTS = 10
  local WAIT_MS = 3000
  local ALARMS = { 0x014C, 0x014D, 0x014E, 0x014F, 0x01E0, 0x01FF }
  local INFO = { 0x0139, 0x0213, 0x020E, 0x9800, 0x9C00 }

  local touched = false -- проба уже командовала серво
  local seq = 1000

  local function say(text) print("f13: " .. tostring(text)) end
  local function short(v) return tostring(v):sub(1, 120) end
  local function now() return TimerRead() end
  local function close() pcall(CloseMBC, 1) end

  local function read1(addr)
    local ok, ret, data = pcall(ReadMBC, addr, "W", 1, 1)
    if ok and ret == 1 and type(data) == "table" and data[1] ~= nil then return data[1] end
    return nil, ok and ("отказ ret=" .. tostring(ret)) or ("ошибка Lua: " .. short(ret))
  end

  -- 0006 и 0007 одним вызовом, как в проекте
  local function servo_words()
    local ok, ret, data = pcall(ReadMBC, 0x0006, "W", 2, 1)
    if ok and type(ret) == "number" and ret > 0 and type(data) == "table"
      and type(data[1]) == "number" and type(data[2]) == "number" then
      return data[1], data[2]
    end
    return nil, nil, ok and ("отказ ret=" .. tostring(ret)) or ("ошибка Lua: " .. short(ret))
  end

  -- новое значение метки пишется напрямую и должно прийти через соединение
  local function mark()
    seq = seq + 1
    if not pcall(WriteModbus, MARK, "W", seq) then return false, "метка не записана" end
    local v, why = read1(MARK)
    if v ~= seq then return false, why or ("прочитано " .. tostring(v) .. " вместо " .. seq) end
    return true
  end

  local function connect(ip, port)
    local ok, ret = pcall(ConnectMBC, ip, port, 1)
    if ok and ret == 0 then return true end
    return false, ok and ("ConnectMBC -> " .. tostring(ret)) or ("ConnectMBC ошибка Lua: " .. short(ret))
  end

  local function find()
    local ips = { "127.0.0.1" }
    if OWN_IP ~= "" then ips[2] = OWN_IP end
    for _, ip in ipairs(ips) do
      for _, port in ipairs(PORTS) do
        for _, station in ipairs(STATIONS) do
          close() -- после отказа соединение не переиспользуется
          pcall(SetTimeOutMBC, 500, 1)
          local up, why = connect(ip, port)
          if not up then
            say(ip .. ":" .. port .. " " .. why)
            break
          end
          local called, set = pcall(SetSlaverMBC, station, 1)
          if called and set == 0 then
            local mine, bad = mark()
            if mine then mine, bad = mark() end
            say(ip .. ":" .. port .. " станция " .. station .. ": " .. (mine and "метки совпали" or bad))
            if mine then return { ip = ip, port = port, station = station } end
          else
            say("SetSlaverMBC " .. station .. " не принят: " .. short(set))
          end
        end
      end
    end
    return nil
  end

  -- true, если можно трогать серво: все коды аварий прочитаны и равны нулю
  local function quiet()
    local clean = true
    local parts = {}
    for _, addr in ipairs(ALARMS) do
      local v, why = read1(addr)
      parts[#parts + 1] = string.format("%04X=%s", addr, v ~= nil and tostring(v) or why)
      if v ~= 0 then clean = false end
    end
    say("аварии: " .. table.concat(parts, "  "))
    parts = {}
    for _, addr in ipairs(INFO) do
      local v, why = read1(addr)
      parts[#parts + 1] = string.format("%04X=%s", addr, v ~= nil and tostring(v) or why)
    end
    say("справочно: " .. table.concat(parts, "  "))
    return clean
  end

  local function snapshot()
    local a, b, why = servo_words()
    if a == nil then return nil, why end
    local extra, out = read1(0x0018), read1(0x9C00)
    return { a = a, b = b, extra = extra, out = out }
  end

  local function show(s)
    return string.format("0006=%s 0007=%s 0018=%s 9C00=%s",
      tostring(s.a), tostring(s.b), tostring(s.extra), tostring(s.out))
  end

  -- одно подключение с самопроверкой в порядке проекта (self-read.md §4)
  local function once(link)
    close()
    pcall(SetTimeOutMBC, 100, 1)
    local up, why = connect(link.ip, link.port)
    if not up then return false, why end
    local called, set = pcall(SetSlaverMBC, link.station, 1)
    if not (called and set == 0) then return false, "SetSlaverMBC -> " .. short(set) end
    for _ = 1, 2 do
      local mine, bad = mark()
      if not mine then return false, bad end
    end
    local a, _, bad = servo_words()
    if a == nil then return false, "0006/0007: " .. bad end
    return true
  end

  -- пауза без разрыва связи: по руководству 4 с без обмена блокируют соединение на минуту
  local function wait_reading(halves)
    for _ = 1, halves do
      DELAY(0.5)
      servo_words()
    end
  end

  -- команда серво, ожидание нужных значений, затем 3 с наблюдения. nil: проверить не удалось
  local function step(link, label, fn, want)
    touched = true
    local t0 = now()
    local ok, err = pcall(fn)
    local call_ms = now() - t0
    local head = label .. ": вызов " .. tostring(call_ms) .. " мс"
    if not ok then
      say(head .. ": команда отказала: " .. short(err))
      return nil
    end
    if call_ms > 3000 then
      say(head .. ": дольше 3 с, переподключаюсь по правилу 4 с")
      local again, why = once(link)
      if not again then
        say(head .. ": не переподключился, " .. why)
        return nil
      end
    end
    local after, tries = nil, 0
    local t1 = now() -- окно ожидания: после вызова и переподключения
    repeat
      local a, b, why = servo_words()
      if a == nil then
        say(head .. ": 0006/0007 не читаются, " .. why)
        return nil
      end
      if a == want and b == want then after = now() - t0 break end
      DELAY(0.02)
      tries = tries + 1
    until now() - t1 > WAIT_MS or tries >= 150
    local r = { want = want, reached = after ~= nil, held = true, stable = true }
    local s, why
    for _ = 1, 6 do
      DELAY(0.5)
      s, why = snapshot()
      if s == nil then
        say(head .. ": чтение пропало, " .. why)
        return nil
      end
      if r.a ~= nil and (s.a ~= r.a or s.b ~= r.b) then r.stable = false end
      r.a, r.b = s.a, s.b
      if s.a ~= want or s.b ~= want then r.held = false end
    end
    r.late = not r.reached and r.a == want and r.b == want
    say(string.format("%s; %s; %s; %s", head,
      after and ("0006/0007=" .. want .. " через " .. tostring(after) .. " мс")
        or ("0006/0007 НЕ стали " .. want .. " за " .. WAIT_MS .. " мс"),
      r.held and "3 с держалось" or "за 3 с " .. want .. " НЕ держалось", show(s)))
    return r
  end

  -- все «выкл» дали 0/0, а все «вкл» — одно и то же ненулевое, но не 257
  local function other_on_value(done)
    local a, b
    for _, r in ipairs(done) do
      if not r.stable then return nil end
      if r.want == 0 then
        if r.a ~= 0 or r.b ~= 0 then return nil end
      else
        if r.a == 0 or r.b == 0 then return nil end
        if a ~= nil and (r.a ~= a or r.b ~= b) then return nil end
        a, b = r.a, r.b
      end
    end
    if a == 257 and b == 257 then return nil end
    return a, b
  end

  local function cycle(link)
    local s, why = snapshot()
    if s == nil then
      say("ВЕРДИКТ: серво НЕ ПРОВЕРЕНО, начальное чтение не прошло: " .. why)
      return
    end
    say("до команд: " .. show(s))
    say("через 3 с начну переключать серво")
    wait_reading(6)
    local plan = { { "выкл (начальный)", RobotServoOff, 0 } }
    for i = 1, CYCLES do
      plan[#plan + 1] = { "вкл №" .. i, RobotServoOn, 257 }
      plan[#plan + 1] = { "выкл №" .. i, RobotServoOff, 0 }
    end
    local done, followed, late = {}, true, {}
    for _, item in ipairs(plan) do
      local r = step(link, item[1], item[2], item[3])
      if r == nil then
        say("ВЕРДИКТ: серво НЕ ПРОВЕРЕНО, прервано на шаге «" .. item[1] .. "»")
        return
      end
      if r.reached and not r.held then
        say("ВЕРДИКТ: серво НЕ ПРОВЕРЕНО, состояние изменилось само на шаге «" .. item[1]
          .. "»; дальше не переключаю")
        quiet()
        return
      end
      done[#done + 1] = r
      if r.late then late[#late + 1] = item[1] elseif not r.reached then followed = false end
    end
    if followed and #late > 0 then
      say("ВЕРДИКТ: 0006/0007 СЛЕДЯТ, но позже 3 с на шагах: " .. table.concat(late, ", ")
        .. ". Напишите, включалось ли серво на самом деле")
      return
    end
    if followed then
      say("ВЕРДИКТ: 0006/0007 СЛЕДЯТ за командами (шагов " .. #done .. "). Сверьте: включалось ли серво "
        .. CYCLES .. " раза")
      return
    end
    local a, b = other_on_value(done)
    if a then
      say("ВЕРДИКТ: 0006/0007 МЕНЯЮТСЯ с командой, но при «вкл» " .. a .. "/" .. b .. ", а не 257/257. "
        .. "Напишите, включалось ли серво на самом деле")
    else
      say("ВЕРДИКТ: 0006/0007 НЕ следят за командами. Напишите, включалось ли серво на самом деле")
    end
    quiet()
  end

  -- TimerRead сам стоит десятки миллисекунд (VRC: ~16): мерится вся серия одной парой отсчётов,
  -- а цена самой серии (паузы, закрытие) снимается пустой серией и вычитается
  local function series(one)
    local t0 = now()
    for i = 1, CONNECTS do
      close()
      local ok, why = one()
      if not ok then return nil, i, why end
      DELAY(0.2)
    end
    return now() - t0
  end

  local function timing(link)
    close() -- дальше долгий счёт таймера: открытое соединение не держим
    local a = now()
    for _ = 1, 20 do now() end
    say(string.format("один TimerRead стоит %.1f мс", (now() - a) / 21))
    local empty = series(function() return true end)
    local runs = {
      { "ConnectMBC", function()
        pcall(SetTimeOutMBC, 100, 1)
        return connect(link.ip, link.port)
      end },
      { "закрыть + подключить + самопроверка", function() return once(link) end },
    }
    for _, item in ipairs(runs) do
      local total, failed, why = series(item[2])
      if total == nil then
        say("подключение " .. failed .. " не прошло: " .. tostring(why) .. "; дальше не пробую")
        say("ВЕРДИКТ: " .. item[1] .. ": НЕ ИЗМЕРЕНО, удачных " .. (failed - 1) .. " из " .. CONNECTS)
        return
      end
      say(string.format("%s: удачных %d из %d, сверх пустой серии в среднем %.0f мс (точность ~ шаг таймера / %d)",
        item[1], CONNECTS, CONNECTS, math.max(0, (total - empty) / CONNECTS), CONNECTS))
    end
  end

  -- конец: серво выкл и это видно по регистрам
  local function leave_off(link)
    if not pcall(RobotServoOff) then say("ВНИМАНИЕ: выключите серво вручную") end
    local s = snapshot()
    if s == nil and once(link) then s = snapshot() end
    for _ = 1, 6 do
      if s == nil or (s.a == 0 and s.b == 0) then break end
      DELAY(0.5)
      s = snapshot()
    end
    if s == nil then
      say("ВНИМАНИЕ: серво в конце не прочитано, проверьте индикатор и выключите вручную")
    elseif s.a ~= 0 or s.b ~= 0 then
      say("ВНИМАНИЕ: серво, похоже, включено, выключите вручную: " .. show(s))
    else
      say("серво в конце: " .. show(s))
    end
  end

  say("старт: КОМАНДУЕТ СЕРВО; ConnectMBC = " .. type(ConnectMBC))
  local had, before = pcall(ReadModbus, MARK, "W")
  if not had or type(before) ~= "number" then
    say("ВЕРДИКТ: 0x17F0 не читается напрямую; серво не трогаю")
  else
    say("прежнее значение 0x17F0 = " .. before)
    local link
    local ok, err = pcall(function()
      TimerOn()
      link = find()
      if not link then
        say("ВЕРДИКТ: свой контроллер не читается; серво не трогаю")
        return
      end
      say("свой контроллер: " .. link.ip .. ":" .. link.port .. ", станция " .. link.station)
      if not quiet() then
        say("ВЕРДИКТ: есть авария или код не прочитан; серво не трогаю")
        return
      end
      cycle(link)
      if touched then leave_off(link) end
      timing(link)
    end)
    if not ok then say("проба прервалась: " .. short(err)) end
    if not ok and touched then leave_off(link) end
    close()
    if not pcall(WriteModbus, MARK, "W", before) then
      say("ВНИМАНИЕ: не вернул 0x17F0, прежнее значение " .. before)
    end
  end
  say("конец")
end
