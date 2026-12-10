@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0src"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m apartment_radar collect
) else (
  python -m apartment_radar collect
)
if errorlevel 1 pause
