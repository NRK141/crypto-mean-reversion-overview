@echo off
setlocal
cd /d "%~dp0"
.venv\Scripts\python.exe live_engine.py export
set "rc=%errorlevel%"
pause
exit /b %rc%
