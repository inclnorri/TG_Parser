@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0src"
for /f "delims=" %%i in ('docker compose ps --status running -q collector 2^>nul') do goto docker
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m apartment_radar review
) else (
  python -m apartment_radar review
)
if errorlevel 1 pause
exit /b
:docker
docker compose exec collector python -m apartment_radar review
if errorlevel 1 pause
