@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run setup_windows.cmd first.
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m pip install -r requirements_live.txt
if errorlevel 1 goto fail
.venv\Scripts\python.exe -m pip check
if errorlevel 1 goto fail
.venv\Scripts\python.exe -m unittest discover -s tests -v
if errorlevel 1 goto fail
if not exist live_config.json copy live_config.example.json live_config.json >nul
echo Live dependency setup passed. Configure dedicated portfolio; run identify_live.cmd, then check_live_connection.cmd.
pause
exit /b 0
:fail
echo Setup failed.
pause
exit /b 1
