@echo off
REM AI CA Office - Backup (data\office.db + data\clients -> backups\ai_ca_office_YYYY-MM-DD_HHMM.zip)
cd /d "%~dp0.."
if not exist "backups" mkdir "backups"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ts=Get-Date -Format 'yyyy-MM-dd_HHmm'; $out=Join-Path (Resolve-Path 'backups') ('ai_ca_office_'+$ts+'.zip'); $items=@('data\office.db','data\clients','config.yaml') | Where-Object { Test-Path $_ }; if(-not $items){ Write-Host '[X] data\office.db / data\clients nahi mila'; exit 1 }; Compress-Archive -Path $items -DestinationPath $out -Force; Write-Host ('[OK] Backup bana: '+$out)"
if errorlevel 1 (
  echo [X] Backup fail. Agar server chal raha hai aur file lock hai to server band karke dobara try karein.
  pause
  exit /b 1
)
echo Is zip ko pen drive / Google Drive par bhi copy kar lein.
pause
