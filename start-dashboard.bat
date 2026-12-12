@echo off
title Qwen Live Dashboard
rem Starts the Qwen Live dashboard and opens it in your browser. Close this window to stop the dashboard.
rem Closing it never stops the TODO loop or the model server.
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.10 or newer is needed: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
    pause
    exit /b 1
)
python -c "import psutil" >nul 2>nul
if errorlevel 1 (
    echo Installing psutil ^(used for CPU, RAM and process info^)...
    python -m pip install --user psutil
)
python dashboard\server.py %*
echo.
echo The dashboard has stopped.
pause
