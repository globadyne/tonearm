@echo off
REM Builds TonearmAgent.exe (single file). Needs Python 3.11+ for Windows.
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --onefile --name TonearmAgent --console tonearm_agent.py
echo.
echo Built dist\TonearmAgent.exe
echo First run:  dist\TonearmAgent.exe --list
echo Then:       dist\TonearmAgent.exe --server YOUR-SERVER-IP:8686 --device "part of your DAC's name"
