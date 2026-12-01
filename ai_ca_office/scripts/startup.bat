@echo off
REM AI CA Office - Windows start hote hi server apne aap chale (bina window ke)
cd /d "%~dp0.."
set "APPDIR=%CD%"

if not exist ".venv\Scripts\pythonw.exe" (
  echo [X] Pehle install.bat chalayein.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=$env:APPDIR; $s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\AI CA Office.lnk'); $s.TargetPath=(Join-Path $d '.venv\Scripts\pythonw.exe'); $s.Arguments='main.py'; $s.WorkingDirectory=$d; $s.WindowStyle=7; $s.Description='AI CA Office server'; $s.Save()"
if errorlevel 1 (
  echo [X] Shortcut nahi bana.
  pause
  exit /b 1
)

echo [OK] Ab Windows start hote hi AI CA Office chupchap chalega.
echo      Shortcut: shell:startup\AI CA Office.lnk
echo      Hatana ho to: Win+R -^> shell:startup -^> "AI CA Office" delete karein.
pause
