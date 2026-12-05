@echo off
cd /d "%~dp0"
if exist "%~dp0dist\ChillEmu\ChillEmu.exe" (
    start "" "%~dp0dist\ChillEmu\ChillEmu.exe" %*
) else if exist "%~dp0dist\ChillEmu.exe" (
    start "" "%~dp0dist\ChillEmu.exe" %*
) else (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py" %*
)
