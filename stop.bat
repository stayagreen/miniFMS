@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo ========================================
echo  Stopping miniFMS service
echo ========================================
echo.

set "FOUND=0"
set "KILLED=0"
set "PID_FILE=data\minifms.pid"

if exist "%PID_FILE%" (
  for /f "usebackq delims=" %%P in ("%PID_FILE%") do (
    set "FOUND=1"
    echo Stopping saved PID %%P ...
    taskkill /F /PID %%P
    if not errorlevel 1 set "KILLED=1"
  )
)

for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":2000" ^| findstr "LISTENING"') do (
  set "FOUND=1"
  echo Stopping port 2000 PID %%P ...
  taskkill /F /PID %%P
  if not errorlevel 1 set "KILLED=1"
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $procs=Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'node.exe' -and $_.CommandLine -and ($_.CommandLine -like '*dist/server.js*' -or $_.CommandLine -like '*dist\server.js*') }; foreach($p in $procs){ Write-Host ('Stopping node process: ' + $p.ProcessId); Stop-Process -Id $p.ProcessId -Force }"

if "!KILLED!"=="1" (
  del "%PID_FILE%" >nul 2>nul
  echo.
  echo miniFMS service stopped.
) else (
  if "!FOUND!"=="1" (
    echo.
    echo Found miniFMS process, but Windows refused to stop it.
    echo Please right-click stop.bat and choose "Run as administrator".
  ) else (
    echo.
    echo No running miniFMS service found.
  )
)

echo.
if /I not "%~1"=="/quiet" pause
