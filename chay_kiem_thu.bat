@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 test_ewms.py
echo.
py -3 bench_replay.py
pause
