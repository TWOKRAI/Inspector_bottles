# Проба платформы — safe

{'host': '127.0.0.1', 'port': 504, 'unit': 2, 'time': '2026-12-07 14:13:05'}

## Выводы

- цикл Motion в простое: 19 Гц (период 52.6 мс, с DELAY 5 мс)
- Mirror (function2) крутится и в простое: 1179 Гц
- СТОП ПЧ при старте пробы: НЕ подтверждён; поза читается: True
- Lua: Lua 5.2, os=table, io=table, bit=nil, bit32=table, string=table, table=table, math=table, coroutine=table, debug=table, pairs=function, ipairs=function, next=function, error=function, select=function, unpack=function, load=function, loadstring=function, setfenv=nil, collectgarbage=function, _G=table
- глобалов и полей таблиц: 2540 (полный список — globals.txt)
- функции, похожие на часы: CVT_GetEndLineTime, CVT_SetCamTrigTime, CVT_SetDOTrigTimeOut, GetCcdDetectTime, GetDoTrigTime, RABDHandEyeTechLib.GetCcdDetectTime, RABDHandEyeTechLib.GetDoTrigTime, RABDHandEyeTechLib.SetCcdDetectTime, RABDHandEyeTechLib.SetDoTrigTime, SetCcdDetectTime, SetDoTrigTime, SetOverlapTime, SetTimeOutMBC, TimerOn, TimerRead, VS_CamTrigDelayTime, VS_CamTrigTimes, VS_SetCamTrigTime, motion.SetOverlapTime, os.clock, os.difftime, os.time, socket.gettime, sys.SetMinAMFtime_C, timerInit, timerPass
- функции точек/позиций: CopyPoint, GetCOP_MCS_Pos, GetCOP_PCS_Pos, GetOnFlyRobotPos, GetOutOfBoundPos, GetPointData, GetTCP_PCS_Pos, Point, PosModeTest, RABDHandEyeTechLib.GetCOP_MCS_Pos, RABDHandEyeTechLib.GetCOP_PCS_Pos, RABDHandEyeTechLib.GetTCP_PCS_Pos, RSG_GetMechPos, RSG_GetUserPos, ReadPoint, RobotPOS, SLS_LoadPoints, SPP_GetPoseData, SetGlobalPoint, SetLocalPoint, SetPointIndex, SetPosErr, SetPosMode, Sync_SetConfig_StaticCoord_Pos, TF_Position_Calibrate, TrqLimit_CHG_TO_PosMode_FBAlignment, UpdatePointFromFile, VS_CalMotionPoint, VS_CalRobotPos, VS_GetMotionPoint, VS_MovTargetVisionPos, WritePoint, motion.GetCommandPosition, motion.GetFeedbackPosition, motion.GetJointCommandPosition, motion.GetJointFeedbackPosition, motion.GetPoint, motion.GetPointData, motion.GetPointDataArch, motion.GetPointDataAux, motion.InPosition, nPoint_Calibrate, nPoint_Trans, sys.GetPointRange, sys.LoadPointFile, sys.SetPointRange, sys.UpdatePointFromFile, xRL.getpoint
- DELAY(0.005) реально длится ≈ 17.03 мс (оценка для таймера без часов)
- часы TimerOn/TimerRead: Δ=7303 за 7.39 с ПК → годны (миллисекунды)
- часы os.clock: Δ=8.547 за 8.11 с ПК → годны (секунды)
- часы os.time: Δ=8 за 8.25 с ПК → годны (секунды)
- все адреса будущих блоков v2 доступны в обе стороны
- ПК FC16 (длина → ок): {30: True, 60: True, 100: True, 123: True}; FC3: {60: True, 125: True}; Lua MultiRead/Write: {30: True, 60: True, 125: True}
- порядок слов DW из Lua: little [lo, hi]
- Lua MultiWrite ↔ чтение ПК: 0 рваных из 1010 — блок виден атомарно
- второе TCP-соединение работает (397 записей); FC16 ПК ↔ MultiRead Lua: {'lua_reads': 1500, 'torn': 16}
- WritePoint → ReadPoint: ReadPoint=function; X: принято, ReadPoint X=301.5 → ЗАПИСАНО; Y: принято, ReadPoint Y=-211.5 → ЗАПИСАНО; Z: принято, ReadPoint Z=-41.5 → ЗАПИСАНО; RZ: принято, ReadPoint RZ=12.5 → ЗАПИСАНО; R: ошибка __temp__\MS.lua:2891: Error : The command is not correct,Valid CMD:X,Y,Z,A,B,C,RX,RY,RZ,H,E,S,F,UF,TF,JRC,COORD,J1,J2,J3,J4,J5,J6,; C: принято, ReadPoint RZ=34.5 → ЗАПИСАНО
- SetGlobalPoint на ходу программы + ReadPoint: совпало (ок) X=305.5 Y=-215.5 Z=-45.5 RZ=45.5 H=0 
- локальная точка 1001: SetLocalPoint 1001 принята; ReadPoint X=502.493125
- RobotHand=0; CVT_GetCVSpeed=0; pose=ok; поза ×0.1: [5025, 2214, -495, 930]
- DI: ок 1=OFF 2=OFF 3=OFF 4=OFF 5=OFF 6=OFF 7=OFF 8=OFF 9=OFF 10=OFF 11=OFF 12=OFF 13=OFF 14=OFF 15=OFF 16=OFF
- [робот] НЕ ЗАВЕРШЕНА: нет ответа на запрос 21778 за 10 с
- [переинициализация] НЕ ЗАВЕРШЕНА: нет ответа на запрос 21779 за 15 с
- [пч] НЕ ЗАВЕРШЕНА: нет ответа на запрос 21780 за 30 с

## Незавершённые проверки

- робот: ProbeError: нет ответа на запрос 21778 за 10 с
- переинициализация: ProbeError: нет ответа на запрос 21779 за 15 с
- пч: ProbeError: нет ответа на запрос 21780 за 30 с
