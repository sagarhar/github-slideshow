@echo off
REM AI CA Office - Install (pehli baar sirf ek baar chalayein)
cd /d "%~dp0.."
title AI CA Office - Install

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [X] Python nahi mila. python.org se Python 3.11+ install karein
  echo     aur install ke time "Add python.exe to PATH" tick zaroor karein.
  echo.
  pause
  exit /b 1
)

echo [1/4] Python version check...
python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo [X] Python 3.11 ya naya chahiye. python.org se update karein.
  pause
  exit /b 1
)

echo [2/4] .venv bana rahe hain...
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 (
    echo [X] venv nahi bana. Python dobara install karein.
    pause
    exit /b 1
  )
)

echo [3/4] Libraries install ho rahi hain (internet chahiye, 2-5 minute)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo [X] pip install fail hua. Internet check karke dobara chalayein.
  pause
  exit /b 1
)

echo [4/4] config.yaml...
if not exist "config.yaml" (
  copy /Y "config.example.yaml" "config.yaml" >nul
  echo     config.yaml bana diya. Ab Notepad mein PIN, keys, numbers bharein.
) else (
  echo     config.yaml pehle se hai - wahi rakha.
)
if not exist "data" mkdir "data"
if not exist "logs" mkdir "logs"

echo.
echo [OK] Install ho gaya! Ab config.yaml save karke start.bat chalayein.
echo      (Tally ke bina try karna ho to scripts\start-demo.bat)
echo.
start "" notepad "config.yaml"
pause
