# Проба платформы — safe

{'host': '127.0.0.1', 'port': 504, 'unit': 2, 'time': '2026-12-07 14:10:26'}

## Выводы

- цикл Motion в простое: 19 Гц (период 53.6 мс, с DELAY 5 мс)
- Mirror (function2) крутится и в простое: 1061 Гц
- СТОП ПЧ при старте пробы: НЕ подтверждён; поза читается: True
- Lua: Lua 5.2, os=table, io=table, bit=nil, bit32=table, string=table, table=table, math=table, coroutine=table, debug=table, pairs=function, ipairs=function, next=function, error=function, select=function, unpack=function, load=function, loadstring=function, setfenv=nil, collectgarbage=function, _G=table
- глобалов и полей таблиц: 2539 (полный список — globals.txt)
- функции, похожие на часы: CVT_GetEndLineTime, CVT_SetCamTrigTime, CVT_SetDOTrigTimeOut, GetCcdDetectTime, GetDoTrigTime, RABDHandEyeTechLib.GetCcdDetectTime, RABDHandEyeTechLib.GetDoTrigTime, RABDHandEyeTechLib.SetCcdDetectTime, RABDHandEyeTechLib.SetDoTrigTime, SetCcdDetectTime, SetDoTrigTime, SetOverlapTime, SetTimeOutMBC, TimerOn, TimerRead, VS_CamTrigDelayTime, VS_CamTrigTimes, VS_SetCamTrigTime, motion.SetOverlapTime, os.clock, os.difftime, os.time, socket.gettime, sys.SetMinAMFtime_C, timerInit, timerPass
- функции точек/позиций: CopyPoint, GetCOP_MCS_Pos, GetCOP_PCS_Pos, GetOnFlyRobotPos, GetOutOfBoundPos, GetPointData, GetTCP_PCS_Pos, Point, PosModeTest, RABDHandEyeTechLib.GetCOP_MCS_Pos, RABDHandEyeTechLib.GetCOP_PCS_Pos, RABDHandEyeTechLib.GetTCP_PCS_Pos, RSG_GetMechPos, RSG_GetUserPos, ReadPoint, RobotPOS, SLS_LoadPoints, SPP_GetPoseData, SetGlobalPoint, SetLocalPoint, SetPointIndex, SetPosErr, SetPosMode, Sync_SetConfig_StaticCoord_Pos, TF_Position_Calibrate, TrqLimit_CHG_TO_PosMode_FBAlignment, UpdatePointFromFile, VS_CalMotionPoint, VS_CalRobotPos, VS_GetMotionPoint, VS_MovTargetVisionPos, WritePoint, motion.GetCommandPosition, motion.GetFeedbackPosition, motion.GetJointCommandPosition, motion.GetJointFeedbackPosition, motion.GetPoint, motion.GetPointData, motion.GetPointDataArch, motion.GetPointDataAux, motion.InPosition, nPoint_Calibrate, nPoint_Trans, sys.GetPointRange, sys.LoadPointFile, sys.SetPointRange, sys.UpdatePointFromFile, xRL.getpoint
- [часы] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2248' in position 32: character maps to <undefined>
- все адреса будущих блоков v2 доступны в обе стороны
- [блоки] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2192' in position 19: character maps to <undefined>
- порядок слов DW из Lua: little [lo, hi]
- [атомарность] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2194' in position 19: character maps to <undefined>
- [робот] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2192' in position 15: character maps to <undefined>
- [переинициализация] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2192' in position 41: character maps to <undefined>
- [пч] НЕ ЗАВЕРШЕНА: 'charmap' codec can't encode character '\u2248' in position 45: character maps to <undefined>

## Незавершённые проверки

- часы: UnicodeEncodeError: 'charmap' codec can't encode character '\u2248' in position 32: character maps to <undefined>
- блоки: UnicodeEncodeError: 'charmap' codec can't encode character '\u2192' in position 19: character maps to <undefined>
- атомарность: UnicodeEncodeError: 'charmap' codec can't encode character '\u2194' in position 19: character maps to <undefined>
- робот: UnicodeEncodeError: 'charmap' codec can't encode character '\u2192' in position 15: character maps to <undefined>
- переинициализация: UnicodeEncodeError: 'charmap' codec can't encode character '\u2192' in position 41: character maps to <undefined>
- пч: UnicodeEncodeError: 'charmap' codec can't encode character '\u2248' in position 45: character maps to <undefined>
