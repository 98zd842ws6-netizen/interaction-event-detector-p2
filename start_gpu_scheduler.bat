@echo off
chcp 65001 >nul
title GPU Scheduler 8790
cd /d "%~dp0"

set "PY=D:\aipower\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo Checking port 8790 ...
netstat -ano | findstr ":8790 " | findstr LISTENING >nul
if %errorlevel% equ 0 (
  set "SVC="
  for /f "delims=" %%R in ('powershell -NoProfile -Command "try{(Invoke-RestMethod http://127.0.0.1:8790/health -TimeoutSec 2).service}catch{''}"') do set "SVC=%%R"
  if "%SVC%"=="gpu-scheduler" (
    echo [INFO] Scheduler already running on 8790. Opening its page ...
    start "" http://127.0.0.1:8790/
  ) else (
    echo [WARN] Port 8790 is used by another program ^(service="%SVC%"^).
    echo        Not opening a page that does not belong to this scheduler.
  )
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
