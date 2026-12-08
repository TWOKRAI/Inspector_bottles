-- f7: намеренная авария по пределу оси Z, чтобы увидеть, что робот сообщает ПК.
--
-- !!! ЭТА ПРОГРАММА ДВИГАЕТ РУКУ И ВЫЗЫВАЕТ АВАРИЮ. ТОЛЬКО Virtual Robot.
-- !!! В настоящий робот НЕ загружать: программа не отличает симулятор от контроллера.
--
-- Движение: только ось 3 (Z). Если Z ниже 0, сначала подъём до 0; затем команда на +1 мм.
-- Выходы НЕ пишет. Пишет ОДИН пользовательский регистр 0x17F0 (номер этапа, метка для ПК):
--   1 готовлюсь, 2 даю команду за предел, 3 команда вернулась, 4 конец программы.
-- Если контроллер остановит программу аварией, этап останется 2, а строки ниже не напечатаются:
-- сбросить аварию в DRAStudio и проверить, что серво выключено.
do
  local SPEED = 10          -- Override, %
  local TOL = 0.05          -- мм
  local TARGET = 1          -- мм выше верхнего положения
  local WAIT_STEPS = 300    -- по 0.05 с, не меньше 15 с на подъём
  local STAGE = 0x17F0

  local function say(text) print("f7: " .. tostring(text)) end

  local function stage(n)
    local ok, err = pcall(WriteModbus, STAGE, "W", n)
    if not ok then say("этап " .. n .. " не записан: " .. tostring(err):sub(1, 120)) end
  end

  local function z()
    local ok, v = pcall(RobotZ)
    if ok and type(v) == "number" then return v end
    return nil
  end

  local function raise_to_zero()
    local v = z()
    if v == nil then
      say("Z перестала читаться: подъёма и команды за предел нет")
      return false
    end
    if math.abs(v) <= TOL then return true end
    say("MovJ(3, 0): поднимаю Z с " .. v)
    local ok, err = pcall(MovJ, 3, 0)
    if not ok then
      say("подъём отказал: " .. tostring(err))
      return false
    end
    for _ = 1, WAIT_STEPS do
      v = z()
      if v ~= nil and math.abs(v) <= TOL then return true end
      DELAY(0.05)
    end
    say("Z не дошла до 0, сейчас " .. tostring(z()))
    return false
  end

  local function provoke()
    say("СЕЙЧАС: MovJ(3, " .. TARGET .. ") — ожидается авария")
    say("если появится авария: 10 с ничего не трогать, снять код и System IO, потом сброс, Stop,")
    say("ещё 10 с подождать и проверить, что серво выключено")
    DELAY(3)
    stage(2)
    local ok, err = pcall(MovJ, 3, TARGET)
    stage(3)
    if ok then
      say("команда вернулась без ошибки Lua")
    else
      say("ошибка Lua: " .. tostring(err))
    end
    DELAY(10) -- серво не выключаем 10 с, чтобы ПК успел увидеть, что стало с ним от самой команды
    say("Z через 10 с = " .. tostring(z()))
  end

  stage(1)
  local start = z()
  say("старт: Z=" .. tostring(start))
  if start == nil then
    say("Z не читается: движения нет")
  elseif start > TOL then
    say("Z выше 0, этого не ожидали: движения нет")
  else
    local ok, err = pcall(function()
      RobotServoOn()
      Override(SPEED)
    end)
    if not ok then
      say("серво или скорость не включились, движения нет: " .. tostring(err))
    else
      DELAY(1)
      if raise_to_zero() then
        DELAY(0.5)
        provoke()
      end
    end
    if not pcall(RobotServoOff) then say("ВНИМАНИЕ: выключите серво вручную") end
  end
  stage(4)
  say("конец")
end
