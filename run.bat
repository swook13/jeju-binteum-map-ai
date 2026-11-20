@echo off
rem Windows launcher. Korean messages and all logic live in src\launcher.py (ASCII only here on purpose).
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.10 or newer is required. Install it from https://www.python.org and run this file again.
  pause
  exit /b 1
)

python -X utf8 src\launcher.py
pause
