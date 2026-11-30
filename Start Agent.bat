@echo off
REM Tonearm Agent: plays from Tonearm to a DAC on this PC, bit-perfect
REM (WASAPI exclusive; DSD as DoP). Start "Start Tonearm.bat" first.
REM To pick a different output device later: run  "Start Agent.bat" choose
cd /d "%~dp0"
if not exist venv\Scripts\python.exe goto nosetup
venv\Scripts\python -c "import sounddevice, websockets" 2>nul
if errorlevel 1 (
  echo Installing the audio components...
  venv\Scripts\python -m pip install -r agent\requirements.txt
)
set CFG=%APPDATA%\TonearmAgent\agent.json
if /i "%~1"=="choose" del "%CFG%" 2>nul
if exist "%CFG%" goto run
echo.
echo Output devices on this PC. Pick your DAC's WASAPI entry:
venv\Scripts\python agent\tonearm_agent.py --list
echo.
set /p DEV=Type the number in [brackets] for your DAC, then press Enter: 
venv\Scripts\python agent\tonearm_agent.py --server 127.0.0.1:8686 --device %DEV% --name "%COMPUTERNAME%"
pause
exit /b 0
:run
venv\Scripts\python agent\tonearm_agent.py
pause
exit /b 0
:nosetup
echo Run "Start Tonearm.bat" once first; it sets up Python for both.
pause
