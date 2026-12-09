@echo off
chcp 65001 >nul
title GPU Scheduler 8790
cd /d "%~dp0"

set "PY=D:\aipower\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo Checking port 8790 ...
netstat -ano | findstr ":8790 " | findstr LISTENING >nul
if %errorlevel% equ 0 (
  echo [INFO] Port 8790 already in use. Scheduler may already be running.
  echo Opening status page ...
  start "" http://127.0.0.1:8790/api/state
  echo.
  pause
  exit /b 0
)

echo Starting GPU Scheduler on 127.0.0.1:8790 ...
echo.
"%PY%" -c "import sys; sys.path.insert(0,'ui'); from scheduler.gpuscheduler import main; raise SystemExit(main())"
echo.
echo [ERROR] Scheduler exited. See messages above.
pause
