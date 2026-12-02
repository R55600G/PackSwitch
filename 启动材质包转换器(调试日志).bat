@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "TEMP=%ROOT%\.cache\tmp"
set "TMP=%ROOT%\.cache\tmp"
set "PIP_CACHE_DIR=%ROOT%\.cache\pip"
set "PYTHONPYCACHEPREFIX=%ROOT%\.cache\pycache"
set "WEBVIEW2_USER_DATA_FOLDER=%ROOT%\.cache\webview"
cd /d "%ROOT%"
"%ROOT%\.venv\Scripts\python.exe" -m app.main
pause
endlocal
