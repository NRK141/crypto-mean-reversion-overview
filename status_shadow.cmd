@echo off
setlocal
cd /d "%~dp0"
.venv\Scripts\python.exe shadow_research.py status
set "rc=%errorlevel%"
pause
exit /b %rc%
