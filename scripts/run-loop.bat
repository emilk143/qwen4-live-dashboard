@echo off
rem Started by the Qwen Live dashboard: runs the TODO loop for one project in this window.
rem   run-loop.bat "D:\Projects\My Game" ["path\to\config.json"]
title Qwen TODO Loop - %~nx1
echo Starting the TODO loop for %1
echo Progress is written to todo-run.log in that folder, and shown in the dashboard.
echo Use "Stop after this task" in the dashboard to stop it between items (Ctrl+C stops it at once).
echo.
if "%~2"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-todo.ps1" -Project "%~1"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-todo.ps1" -Project "%~1" -Config "%~2"
)
echo.
echo The TODO loop has finished. This window closes by itself in 2 minutes (press a key to close it now).
timeout /t 120 >nul
exit
