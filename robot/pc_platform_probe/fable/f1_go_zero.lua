-- f1go: перед пробой f1 выводит руку в вытянутое положение (J2 = 0, затем J1 = 0).
--
-- !!! ЭТА ЧАСТЬ ДВИГАЕТ РУКУ. ТОЛЬКО Virtual Robot. В настоящий робот НЕ загружать:
-- !!! программа не отличает симулятор от контроллера.
--
-- MovJ на VRC раньше не исполнялся. Аргумент 0 выбран безопасным при любом смысле команды:
-- если это абсолютный угол, ось поворачивается к нулю; если относительный, рука не сдвинется
-- и блок напишет «не дошла».
do
  local SPEED = 10                  -- Override, %
  local J1_LIM, J2_LIM = 120, 140   -- старт вне этих пределов: отказ без движения (как в x9)
  local TOL = 0.05                  -- градусы
  local WAIT_STEPS = 300            -- по 0.05 с, не меньше 15 с на ось

  local function say(text) print("f1go: " .. tostring(text)) end

  local function angle(f)
    local ok, v = pcall(f)
    if ok and type(v) == "number" then return v end
    return nil
  end

  local function to_zero(axis, getter)
    say("MovJ(" .. axis .. ", 0)")
    local ok, err = pcall(MovJ, axis, 0)
    if not ok then
      say("MovJ отказ: " .. tostring(err))
      return false
    end
    for _ = 1, WAIT_STEPS do
      local v = angle(getter)
      if v ~= nil and math.abs(v) <= TOL then return true end
      DELAY(0.05)
    end
    say("J" .. axis .. " не дошла до 0, сейчас " .. tostring(angle(getter)))
    return false
  end

  local j1, j2 = angle(RobotJ1), angle(RobotJ2)
  say("старт: J1=" .. tostring(j1) .. " J2=" .. tostring(j2))
  if j1 == nil or j2 == nil then
    say("суставы не читаются: движения нет")
  elseif math.abs(j1) > J1_LIM or math.abs(j2) > J2_LIM then
    say("старт вне пределов: движения нет")
  elseif math.abs(j1) <= TOL and math.abs(j2) <= TOL then
    say("рука уже вытянута: движения нет")
  else
    local ok, err = pcall(function()
      RobotServoOn()
      Override(SPEED)
    end)
    if not ok then
      say("серво или скорость не включились, движения нет: " .. tostring(err))
    else
      DELAY(0.5)
      if to_zero(2, RobotJ2) and to_zero(1, RobotJ1) then
        DELAY(0.5)
        say("рука вытянута")
      end
    end
  end
  say("итог: J1=" .. tostring(angle(RobotJ1)) .. " J2=" .. tostring(angle(RobotJ2)))
end

