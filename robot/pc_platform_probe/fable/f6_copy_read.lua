-- f6: читает ли программа копию серво, которую делает контроллер (вкладка MonitorAddress),
-- и замечает ли она, что копирование не идёт.
--
-- НУЖНА настройка MonitorAddress: Enable, Count 2, строка 1: 0018 -> 17F8, строка 2: 17FA -> 17FB.
-- Руку НЕ двигает. Выходы НЕ пишет. Пишет ОДИН регистр 0x17FA (счётчик). 0x17F8 и 0x17FB
-- только читает. Серво: выключить, включить, выключить.
-- ТОЛЬКО Virtual Robot.
-- !!! Если строка «f6: конец» НЕ напечатана, серво могло остаться включённым: выключить вручную.
do
  local function say(text) print("f6: " .. tostring(text)) end

  local SERVO_COPY, ECHO_OUT, ECHO_IN = 0x17F8, 0x17FA, 0x17FB
  local STEP, TRIES = 0.05, 40 -- ждём не меньше 40 x 0.05 с = 2 с

  local function read(a)
    local ok, v = pcall(ReadModbus, a, "W")
    if ok and type(v) == "number" then return v end
    say(string.format("ошибка чтения %04X: %s", a, tostring(v):sub(1, 120)))
    return nil
  end

  -- Ждёт значение; возвращает номер опроса (0 = уже было) или nil.
  local function wait_for(a, want)
    local v
    for i = 0, TRIES do
      v = read(a)
      if v == want then return i, v end
      if v == nil then break end
      if i < TRIES then DELAY(STEP) end
    end
    return nil, v
  end

  local counter = 1
  local start = read(ECHO_IN)
  if start then counter = (start + 1000) % 30000 + 1 end -- не совпасть с прошлым запуском

  -- Пишет новое число и ждёт, пока контроллер перенесёт его в 0x17FB.
  local function alive()
    counter = counter % 30000 + 1
    local ok, err = pcall(WriteModbus, ECHO_OUT, "W", counter)
    if not ok then
      say("ошибка записи 17FA: " .. tostring(err):sub(1, 120))
      return false, "запись не прошла"
    end
    local polls, got = wait_for(ECHO_IN, counter)
    if polls then return true, "счётчик " .. counter .. " дошёл, опросов " .. polls end
    return false, "счётчик " .. counter .. " НЕ дошёл, в 17FB " .. tostring(got)
  end

  local echo_ok, echo_all, copy_ok, copy_all = 0, 0, 0, 0
  local failed = {}

  local function check_echo()
    local ok, text = alive()
    echo_all = echo_all + 1
    if ok then echo_ok = echo_ok + 1 end
    return text
  end

  local function pass(servo, title, want)
    say("переключаю серво: " .. title .. " (до команды копия = " .. tostring(read(SERVO_COPY)) .. ")")
    if not pcall(servo) then failed[#failed + 1] = title end
    local polls, got = wait_for(SERVO_COPY, want)
    copy_all = copy_all + 1
    if polls then
      copy_ok = copy_ok + 1
      say(title .. ": копия серво = " .. want .. ", опросов " .. polls)
    else
      say(title .. ": копия серво НЕ стала " .. want .. ", в 17F8 " .. tostring(got))
    end
    DELAY(1)
    say(title .. ": " .. check_echo())
    say(title .. ": через 1 с копия серво = " .. tostring(read(SERVO_COPY)))
  end

  say("на старте: 17F8=" .. tostring(read(SERVO_COPY)) .. " 17FB=" .. tostring(start))
  for k = 1, 5 do say("проверка " .. k .. ": " .. check_echo()) end

  pass(RobotServoOff, "A выкл", 0)
  pass(RobotServoOn, "B вкл", 1)
  pass(RobotServoOff, "C выкл", 0)

  say("--- итог")
  say("счётчик дошёл " .. echo_ok .. " из " .. echo_all)
  say("копия серво совпала с командой " .. copy_ok .. " из " .. copy_all)
  if echo_ok == echo_all then
    say("КОПИРОВАНИЕ ИДЁТ")
    if copy_ok < copy_all then say("копирование идёт, но копия серво с командой не совпала") end
  else
    say("КОПИРОВАНИЕ НЕ ИДЁТ или идёт с пропусками: значению 17F8 верить нельзя")
    say("проверьте: Enable, Count 2, строка 2: 17FA -> 17FB, затем Set")
  end
  for _, title in ipairs(failed) do say("ВНИМАНИЕ: серво не переключилось в проходе " .. title) end
  if #failed > 0 then say("проверьте серво вручную") end
  say("конец")
end
