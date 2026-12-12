@echo off
rem Started by the Qwen dashboard: plays the game in a normal window.  play-game.bat "<project>" [entry.py ^| -m package.module]
title Play - %~nx1
cd /d "%~1"
set PYTHONDONTWRITEBYTECODE=1
set ENTRY=%~2
if "%ENTRY%"=="" set ENTRY=main.py
if "%ENTRY%"=="-m" (python -m %3) else (python "%ENTRY%")
if errorlevel 1 pause
