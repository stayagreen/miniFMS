@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist "%ProgramFiles%\nodejs\node.exe" (
  "%ProgramFiles%\nodejs\node.exe" --experimental-sqlite "dist\server.js"
) else (
  node --experimental-sqlite "dist\server.js"
)
