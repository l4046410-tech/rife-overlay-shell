@echo off
REM ============================================================
REM  游戏启动模板
REM  改下面三处路径后另存为本地版本（不要把本地路径提交上来）
REM ============================================================
setlocal

set GAME_EXE=E:\path\to\your\game.exe
set RUNTIME_EXE=D:\path\to\runtime\victory.exe
set GAME_DIR=E:\path\to\your

REM 日志目录
if not exist "%~dp0..\logs" mkdir "%~dp0..\logs"
set LOG=%~dp0..\logs\run_%RANDOM%.log

REM ===== 键鼠 =====
set LARP_CONTROLS=mnk
set VICTORY_KBM_GTA=1

REM ===== 画面正确性：某些卡上 =1 会让角色脸部/材质渲染成纯黑 =====
set VICTORY_CARD_WINDOWS_LEAN=0
set VICTORY_AMBIENT=0.8
set VICTORY_AMBIENT_AIR=0

REM ===== 搬运与并发（移植层调优，按需保留）=====
set VICTORY_TEXTURE_NO_WAIT=1
set VICTORY_RELAY=2
set VICTORY_WIDE_BACK=1
set VICTORY_CARD_REHASH_RUNS=1
set VICTORY_JOIN_COPIES=1
set VICTORY_INDIRECT_WINDOW=1
set VICTORY_RELAY_COPY=1
set VICTORY_CARD_STEPS=2
set VICTORY_INDIRECT_BATCH=2
set VICTORY_MAP_THREADS=1
set VICTORY_TITLE_PRIORITIES=0
set VICTORY_CARD_AWAKE=1
set VICTORY_SHOW_AFTER=1
set VICTORY_RESIDENCY=1
set VICTORY_FALLBACK_HEAPS=1
set VICTORY_SWEEP_PER_HEAP=1
set VICTORY_XMA_REFILL=1
set VICTORY_INPLACE=1
set VICTORY_LIST_LAZY=1
set VICTORY_WINDOW_EXACT=1
set VICTORY_PORT_CONSTANTS=1
set VICTORY_PORT_DESCRIPTORS=1
set VICTORY_PORT_CBV=1
set VICTORY_PORT_GUARD=1
set VICTORY_PORT_JOURNAL=1
set VICTORY_THIN=1
set VICTORY_JOIN_PARTS=8
set VICTORY_UPLOAD_AHEAD=1

echo ==========================================================
echo   starting game
echo   log: %LOG%
echo ==========================================================

REM --console series-s 让程序内部按更小的预算渲染（实测 GPU 时间 153ms -> 1ms）
"%RUNTIME_EXE%" run "%GAME_EXE%" --console series-s --execute > "%LOG%" 2>&1

echo.
echo game exited. log: %LOG%
pause
