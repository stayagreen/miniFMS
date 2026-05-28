@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo ========================================
echo  miniFMS restarting
echo ========================================
echo.

call stop.bat /quiet
del "data\minifms.pid" >nul 2>nul

if not exist "node_modules" (
  echo node_modules not found. Installing dependencies...
  call npm.cmd install --cache .npm-cache
  if errorlevel 1 (
    echo.
    echo Install failed. Please check Node.js and npm.
    pause
    exit /b 1
  )
)

echo Building project...
call npm.cmd run build
if errorlevel 1 (
  echo.
  echo Build failed. Please check errors above.
  pause
  exit /b 1
)

echo.
echo Restart complete. Starting service now.
echo URL: http://localhost:2000
echo Default username: admin
echo Default password: admin
echo.
echo Keep this window open while using miniFMS.
echo Press Ctrl+C to stop service.
echo.

call service.bat

echo.
echo miniFMS stopped.
pause
