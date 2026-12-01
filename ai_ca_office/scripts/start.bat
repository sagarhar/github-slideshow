@echo off
REM AI CA Office - Start (Tally ke saath)
cd /d "%~dp0.."
title AI CA Office - Server (ye window band na karein)

if not exist ".venv\Scripts\python.exe" (
  echo [X] Pehle install.bat chalayein.
  pause
  exit /b 1
)
if not exist "config.yaml" copy /Y "config.example.yaml" "config.yaml" >nul

call ".venv\Scripts\activate.bat"

REM 5 second baad browser khulega (server tab tak chal jayega)
start "" /b cmd /c "ping -n 6 127.0.0.1 >nul & start "" http://localhost:8000"

echo AI CA Office chal raha hai: http://localhost:8000
echo Band karne ke liye ye window band karein ya Ctrl+C dabayein.
echo.
python main.py %*

echo.
echo Server band ho gaya.
pause
