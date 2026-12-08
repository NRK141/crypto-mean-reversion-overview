@echo off
setlocal
cd /d "%~dp0"
.venv\Scripts\python.exe live_engine.py universe
set "rc=%errorlevel%"
pause
exit /b %rc%
