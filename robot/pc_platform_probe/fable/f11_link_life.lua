-- f11: живучесть соединения программы со СВОИМ контроллером: простой, Pause, Stop и новый запуск.
--
-- !!! ТОЛЬКО Virtual Robot. В настоящий робот НЕ загружать.
-- Руку НЕ двигает, серво НЕ командует, выходы НЕ пишет.
-- Пишет два пользовательских регистра: 0x17F0 (метка) и 0x17F1 (отметка прерывания:
-- отрицательное число; чужие положительные остатки в регистре за неё не принимаются).
--
-- 1. Весь файл вставить в main.lua, нажать Run.
-- 2. По строке «СЕЙЧАС: Pause» нажать Pause, подождать 10 секунд, продолжить.
-- 3. По строке «СЕЙЧАС: Stop» нажать Stop и СРАЗУ (не позже 10 секунд) снова Run.
-- 4. Прислать все строки "f11:" обоих запусков, даже если второй начал всё сначала.
do
  local IP, PORT, STATION = "127.0.0.1", 504, 2
  local MARK, FLAG = 0x17F0, 0x17F1
  local NOCLOCK = -30001 -- прервали, но часов нет
  local seq = 0

  local function say(text) print("f11: " .. tostring(text)) end

  -- мс от старта; nil, если таймера нет
  local function ms()
    local ok, t = pcall(TimerRead)
    if ok then return t end
    return nil
  end

  local function seconds()
    local ok, t = pcall(function() return os.time() end)
    if ok then return t end
    return nil
  end

  local function close(group) pcall(CloseMBC, group) end

  local function connect(group)
    pcall(SetTimeOutMBC, 500, group)
    local ok, ret = pcall(ConnectMBC, IP, PORT, group)
    if not ok then return false, "ошибка Lua: " .. tostring(ret):sub(1, 100) end
    if ret ~= 0 then return false, "ConnectMBC вернул " .. tostring(ret) end
    pcall(SetSlaverMBC, STATION, group)
    return true
  end

  -- свежее чтение: новая метка записана напрямую и прочитана через соединение
  local function alive(group)
    seq = seq + 1
    local wrote, err = pcall(WriteModbus, MARK, "W", seq)
    if not wrote then return false, "метка не записана: " .. tostring(err):sub(1, 80) end
    local ok, ret, data = pcall(ReadMBC, MARK, "W", 1, group)
    if not ok then return false, "ошибка Lua: " .. tostring(ret):sub(1, 100) end
    if ret ~= 1 or type(data) ~= "table" then return false, "отказ ret=" .. tostring(ret) end
    if data[1] ~= seq then return false, "старое значение " .. tostring(data[1]) .. " вместо " .. seq end
    return true
  end

  local function reopen(group)
    close(group)
    local ok, why = connect(group)
    if not ok then return false, why end
    return alive(group)
  end

  -- значение для 0x17F1: время со знаком минус, -30000..-1
  local function stamp()
    local s = seconds()
    if s then return -(s % 30000 + 1) end
    return NOCLOCK
  end

  -- сколько секунд прошло с отметки; nil, если неизвестно
  local function since(mark)
    local now = stamp()
    if mark == NOCLOCK or now == NOCLOCK then return nil end
    return (mark - now) % 30000
  end

  -- что помогает после отказа; true, если соединение вернулось
  local function recover()
    local ok, why = reopen(1)
    if ok then
      say("восстановление: Close и Connect помогли сразу")
      return true
    end
    say("восстановление: сразу не помогло, " .. why)
    local other, why2 = reopen(2)
    say("восстановление: соединение №2 " .. (other and "читает" or ("не читает, " .. why2)))
    close(2)
    for i = 1, 18 do
      DELAY(5)
      if reopen(1) then
        say("восстановление: заработало через " .. i * 5 .. " с ожидания")
        return true
      end
    end
    say("восстановление: за 90 с не заработало")
    return false
  end

  local function after_idle(gap)
    DELAY(gap)
    local ok, why = alive(1)
    say("простой " .. gap .. " с без обмена: " .. (ok and "чтение прошло" or ("отказ, " .. why)))
    if ok then return true end
    return recover()
  end

  -- читает раз в 0,5 с; замечает перерыв в работе программы не короче 8 с (правило RL: 4 с)
  local function watch(turns, tick)
    local gap_ms, gap_s, fail, after = 0, 0, nil, 0
    local last_ms, last_s = ms(), seconds()
    for _ = 1, turns do
      if tick then tick() end
      DELAY(0.5)
      local ok, why = alive(1)
      local now_ms, now_s = ms(), seconds()
      if now_ms and last_ms then gap_ms = math.max(gap_ms, now_ms - last_ms) end
      if now_s and last_s then gap_s = math.max(gap_s, now_s - last_s) end
      last_ms, last_s = now_ms, now_s
      if not ok then
        fail = why
        break
      end
      if gap_ms >= 8000 or gap_s >= 8 then
        after = after + 1
        if after > 6 then break end
      end
    end
    return gap_ms >= 8000 or gap_s >= 8, fail, gap_ms, gap_s
  end

  local function body()
    local was = nil
    pcall(function() was = ReadModbus(FLAG, "W") end)
    if was and was > 32767 then was = was - 65536 end -- если читается без знака
    say("старт: признак прошлого запуска = " .. tostring(was))
    pcall(TimerOn)
    local ok, why = connect(1)
    if ok then ok, why = alive(1) end

    if was ~= nil and was < 0 then
      local passed = since(was)
      local when = passed and ("через " .. passed .. " с после прерывания") or "(сколько прошло, неизвестно)"
      say("прошлый запуск прерван при открытом соединении, запуск " .. when)
      if not ok then
        say("ВЕРДИКТ Stop: новый запуск " .. when .. " не читает, " .. why)
        recover()
      elseif passed == nil then
        say("ВЕРДИКТ Stop: читает; напишите, сколько секунд прошло между Stop и Run")
      elseif passed <= 15 then
        say("ВЕРДИКТ Stop: новый запуск " .. when .. " подключился и читает")
      else
        say("ВЕРДИКТ Stop: НЕ ПРОВЕРЕНО, прошло " .. passed .. " с, а Run нужен сразу после Stop")
      end
      return
    end

    if not ok then
      say("ВЕРДИКТ: соединения нет, " .. why .. "; остальное НЕ ПРОВЕРЕНО")
      return
    end
    say("соединение открыто, чтение прошло")

    for _, gap in ipairs({ 2, 6, 15 }) do
      if not after_idle(gap) then return say("дальше не проверяю: соединения нет") end
    end

    close(1)
    DELAY(6)
    ok, why = reopen(1)
    say("Close, 6 с простоя, Connect: " .. (ok and "чтение прошло" or ("отказ, " .. why)))
    if not ok and not recover() then return say("дальше не проверяю: соединения нет") end

    say("СЕЙЧАС: Pause. Нажмите Pause, подождите 10 с и продолжите (жду 40 с)")
    local paused, fail, gap_ms, gap_s = watch(80)
    say(string.format("пауза: самый длинный перерыв %s мс по таймеру, %s с по часам", tostring(gap_ms), tostring(gap_s)))
    if paused then
      say("ВЕРДИКТ Pause: после перерыва " .. (fail and ("чтение отказало, " .. fail) or "чтение проходит"))
    else
      say("ВЕРДИКТ Pause: НЕ ПРОВЕРЕНО, перерыв 8 с не замечен (если Pause нажимали, напишите)")
      if fail then say("при этом чтение отказало, " .. fail) end
    end
    if fail and not recover() then return say("дальше не проверяю: соединения нет") end

    local function mark_time() pcall(WriteModbus, FLAG, "W", stamp()) end
    mark_time()
    say("СЕЙЧАС: Stop. Нажмите Stop и сразу, не позже 10 с, снова Run (жду 30 с)")
    local _, fail2 = watch(60, mark_time)
    say("ВЕРДИКТ Stop: НЕ ПРОВЕРЕНО, кнопку Stop не нажали" .. (fail2 and (", чтение отказало: " .. fail2) or ""))
  end

  local ok, err = pcall(body)
  if not ok then say("проба прервалась: " .. tostring(err):sub(1, 150)) end
  pcall(WriteModbus, FLAG, "W", 0)
  close(1)
  close(2)
  say("конец")
end
