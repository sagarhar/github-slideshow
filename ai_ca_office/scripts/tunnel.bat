@echo off
REM AI CA Office - Cloudflare quick tunnel (phone + WhatsApp webhook ke liye HTTPS URL)
cd /d "%~dp0.."
title AI CA Office - Cloudflare Tunnel (ye window band na karein)

set "CF="
where cloudflared >nul 2>nul && set "CF=cloudflared"
if not defined CF if exist "tools\cloudflared.exe" set "CF=tools\cloudflared.exe"

if not defined CF (
  echo cloudflared nahi mila - install kar rahe hain...
  where winget >nul 2>nul
  if not errorlevel 1 (
    winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
    where cloudflared >nul 2>nul && set "CF=cloudflared"
    if not defined CF if exist "%ProgramFiles(x86)%\cloudflared\cloudflared.exe" set "CF=%ProgramFiles(x86)%\cloudflared\cloudflared.exe"
    if not defined CF if exist "%ProgramFiles%\cloudflared\cloudflared.exe" set "CF=%ProgramFiles%\cloudflared\cloudflared.exe"
  )
)

if not defined CF (
  echo winget se nahi hua - seedha download kar rahe hain...
  if not exist "tools" mkdir "tools"
  powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe' -OutFile 'tools\cloudflared.exe'"
  if exist "tools\cloudflared.exe" set "CF=tools\cloudflared.exe"
)

if not defined CF (
  echo [X] cloudflared download nahi hua. Internet check karein ya
  echo     https://github.com/cloudflare/cloudflared/releases se cloudflared-windows-amd64.exe
  echo     download karke "tools\cloudflared.exe" naam se rakhein.
  pause
  exit /b 1
)

echo.
echo ================================================================
echo  Neeche "https://xxxx.trycloudflare.com" wala URL aayega.
echo  - Phone par yahi URL kholein (app install ke liye HTTPS chahiye)
echo  - WhatsApp webhook: https://xxxx.trycloudflare.com/webhook/whatsapp
echo  Dhyan dein: ye URL har restart par BADAL jata hai.
echo  Pehle start.bat chalu hona chahiye.
echo ================================================================
echo.
"%CF%" tunnel --url http://localhost:8000
pause
