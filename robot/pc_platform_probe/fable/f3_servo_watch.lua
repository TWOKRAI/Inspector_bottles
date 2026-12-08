-- f3: совпадает ли чтение системных входов/выходов с вкладкой System IO, пока серво включено.
--
-- Руку НЕ двигает. Выходы НЕ пишет. Включает серво на 20 секунд и выключает.
-- ТОЛЬКО Virtual Robot (функции dio.* не описаны в руководстве).
-- !!! Если строка «f3: конец» НЕ напечатана, серво могло остаться включённым: выключить вручную.
do
  local function say(text) print("f3: " .. tostring(text)) end

  local d = type(dio) == "table" and dio or {}

  local function value(f, ...)
    if type(f) ~= "function" then return "нет" end
    local ok, v = pcall(f, ...)
    if not ok then return "ошибка" end
    return tostring(v)
  end

  -- Каналы 0..7 одной строкой; «?» = не 0 и не 1.
  local function bits(f)
    local s = {}
    for ch = 0, 7 do
      local v = value(f, ch)
      s[#s + 1] = (v == "0" or v == "1") and v or "?"
    end
    return table.concat(s)
  end

  local function servo(f, name)
    local ok, err = pcall(f)
    if not ok then say(name .. " не прошла: " .. tostring(err)) end
    return ok
  end

  local function watch(phase, seconds)
    for t = 1, seconds do
      DELAY(1)
      say(phase .. " " .. t .. "с: DI=" .. bits(d.GetSysDI) .. " DO=" .. bits(d.GetSysDO) ..
        " DIs=" .. value(d.GetSysDIs) .. " DOs=" .. value(d.GetSysDOs))
    end
  end

  say("знаки слева направо = номера 1..8 на вкладке System IO (предположительно)")
  servo(RobotServoOff, "RobotServoOff")
  watch("серво ВЫКЛ", 3)
  say(">>> ВКЛЮЧАЮ СЕРВО на 20 с: смотрите System DO 2 и 8 <<<")
  local on = servo(RobotServoOn, "RobotServoOn")
  if on then watch("серво ВКЛ", 20) end
  say(">>> ВЫКЛЮЧАЮ СЕРВО <<<")
  local off = servo(RobotServoOff, "RobotServoOff")
  watch(off and "серво ВЫКЛ" or "серво ?", 3)
  if not off then say("ВНИМАНИЕ: выключите серво вручную") end
  say("конец")
end
