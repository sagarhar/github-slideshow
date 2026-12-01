@echo off
REM AI CA Office - DEMO mode (Tally ke bina, fake ledgers)
cd /d "%~dp0.."
title AI CA Office - DEMO (Tally ke bina)

if not exist ".venv\Scripts\python.exe" (
  echo [X] Pehle install.bat chalayein.
  pause
  exit /b 1
)
if not exist "config.yaml" copy /Y "config.example.yaml" "config.yaml" >nul

call ".venv\Scripts\activate.bat"

start "" /b cmd /c "ping -n 6 127.0.0.1 >nul & start "" http://localhost:8000"

echo DEMO mode: Tally se kuch post NAHI hoga, sab fake ledgers par.
echo http://localhost:8000
echo.
python main.py --demo %*

echo.
echo Server band ho gaya.
pause
