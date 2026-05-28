@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo ========================================
echo  miniFMS starting
echo ========================================
echo.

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

if not exist "dist\server.js" (
  echo Build files not found. Building project...
  call npm.cmd run build
  if errorlevel 1 (
    echo.
    echo Build failed. Please check errors above.
    pause
    exit /b 1
  )
)

echo.
echo Open this URL after service starts:
echo http://localhost:2000
echo.
echo LAN access:
echo http://YOUR-LAN-IP:2000
echo.
echo Default username: admin
echo Default password: admin
echo.
echo Press Ctrl+C to stop service.
echo.

if exist "%ProgramFiles%\nodejs\node.exe" (
  "%ProgramFiles%\nodejs\node.exe" --experimental-sqlite "dist\server.js"
) else (
  node --experimental-sqlite "dist\server.js"
)

echo.
echo miniFMS stopped.
pause
