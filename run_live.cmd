@echo off
setlocal
cd /d "%~dp0"
.venv\Scripts\python.exe live_engine.py run --confirm-live
set "rc=%errorlevel%"
pause
exit /b %rc%
