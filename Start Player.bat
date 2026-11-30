@echo off
REM Tonearm player only, for a PC that isn't running the Tonearm server.
REM It finds the server on your network; choose the output device in the app.
cd /d "%~dp0"
title Tonearm player
set PY=python
where py >nul 2>nul && set PY=py -3
if exist venv\Scripts\python.exe goto ready
echo Setting up the Tonearm player. This takes a minute...
%PY% -m venv venv
if errorlevel 1 goto nopython
venv\Scripts\python -m pip install -r agent\requirements.txt
if errorlevel 1 goto failed
:ready
venv\Scripts\python agent\tonearm_agent.py
pause
exit /b 0
:nopython
echo Python 3.11 or newer is needed: python.org (tick "Add python.exe to PATH").
start "" https://www.python.org/downloads/
pause
exit /b 1
:failed
echo Setup didn't finish; the messages above say why.
pause
exit /b 1
