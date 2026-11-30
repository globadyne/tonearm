@echo off
REM Tonearm for Windows. Double-click to start; Tonearm opens in your browser.
REM Music folders and the output device are chosen in the app.
cd /d "%~dp0"
title Tonearm
set PY=python
where py >nul 2>nul && set PY=py -3
if exist venv\Scripts\python.exe goto ready
echo Setting up Tonearm for the first time. This takes a minute or two...
%PY% -m venv venv
if errorlevel 1 goto nopython
venv\Scripts\python -m pip install --upgrade pip >nul
venv\Scripts\python -m pip install -r requirements.txt -r agent\requirements.txt
if errorlevel 1 goto failed
:ready
venv\Scripts\python -c "import sounddevice, websockets" >nul 2>nul
if errorlevel 1 venv\Scripts\python -m pip install -r agent\requirements.txt
REM The player for this PC's DAC runs minimized beside the server and stops with it.
start "Tonearm player" /min venv\Scripts\python agent\tonearm_agent.py --server 127.0.0.1:8686 --follow-server
set TONEARM_OPEN_BROWSER=1
echo.
echo Tonearm is running and opens in your browser.
echo Keep this window open while you listen. Close it to stop Tonearm.
echo.
venv\Scripts\python -m server.main
exit /b 0
:nopython
echo Python 3.11 or newer is needed. Install it from python.org, ticking
echo "Add python.exe to PATH", then double-click this file again.
start "" https://www.python.org/downloads/
pause
exit /b 1
:failed
echo Setup didn't finish; the messages above say why.
pause
exit /b 1
