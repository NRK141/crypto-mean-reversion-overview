@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\mean_reversion_task.ps1" -Mode status %*
set "rc=%errorlevel%"
pause
exit /b %rc%
