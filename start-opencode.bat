@echo off
setlocal
cd /d "%~dp0"
set "XDG_CONFIG_HOME=%CD%\runtime\opencode-env\config"
set "XDG_DATA_HOME=%CD%\runtime\opencode-env\data"
set "XDG_STATE_HOME=%CD%\runtime\opencode-env\state"
set "XDG_CACHE_HOME=%CD%\runtime\opencode-env\cache"
if exist "runtime\opencode-cli\node_modules\opencode-windows-x64\bin\opencode.exe" (
  "runtime\opencode-cli\node_modules\opencode-windows-x64\bin\opencode.exe" serve --hostname 127.0.0.1 --port 4096 %*
) else (
  call opencode.cmd serve --hostname 127.0.0.1 --port 4096 %*
)
