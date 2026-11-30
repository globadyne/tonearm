@echo off
REM Tonearm Core for Windows. Double-click to run. First run sets everything up.
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist venv\Scripts\python.exe (
  echo Setting up Tonearm for the first time. This takes a minute...
  %PY% -m venv venv || (echo Python 3.11 or newer is needed: https://www.python.org/downloads/ & pause & exit /b 1)
  venv\Scripts\python -m pip install --upgrade pip >nul
  venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
if not exist tonearm.conf (
  copy tonearm.conf.example tonearm.conf >nul
  echo.
  echo Created tonearm.conf. Set TONEARM_MUSIC to your music folders, then run this again.
  notepad tonearm.conf
  exit /b 0
)
venv\Scripts\python -m server.main
pause
