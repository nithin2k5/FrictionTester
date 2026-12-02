@echo off
rem Friction Tester - start the app. The console window shows the PLC / operator log.
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" (
    echo The app is not installed yet - run install.bat first.
    pause
    exit /b 1
)
"venv\Scripts\python.exe" main.py
if errorlevel 1 pause
