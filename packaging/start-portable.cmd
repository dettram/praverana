@echo off
setlocal
cd /d "%~dp0"
start "" "Praverana.exe"
timeout /t 5 /nobreak >nul
start "" "http://127.0.0.1:8765/app"
endlocal
